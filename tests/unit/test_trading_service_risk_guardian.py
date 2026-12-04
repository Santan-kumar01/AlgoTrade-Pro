from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.core.exceptions import (
    AssetExposureExceededError,
    ConsecutiveLossCooldownActiveError,
    DailyLossLimitExceededError,
    InvalidTradeAmountError,
    OrderNotionalExceededError,
    PriceDeviationExceededError,
    RiskBlockedError,
    StalePriceError,
    TradingFrequencyExceededError,
)
from src.models import Asset, RiskPolicy, Transaction, Wallet
from src.schemas.pricing import PriceResponse
from src.schemas.risk import RiskDecision, RiskReasonCode
from src.services.pricing_service import PricingService
from src.services.risk_guardian_service import RiskGuardianService
from src.services.trading_service import TradingService


class _MockTxContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            if hasattr(self.session, "rollback"):
                await self.session.rollback()
        return False


@pytest.fixture
def risk_trading_setup():
    user_id = uuid4()
    asset_id = uuid4()
    wallet_id = uuid4()

    wallet = MagicMock(spec=Wallet)
    wallet.id = wallet_id
    wallet.user_id = user_id
    wallet.balance = Decimal("50000.00000000")
    wallet.currency = "USD"

    asset = MagicMock(spec=Asset)
    asset.id = asset_id
    asset.symbol = "BTC"
    asset.currency = "USD"
    asset.is_active = True

    policy = RiskPolicy(
        is_global=True,
        max_order_notional=Decimal("15000.00000000"),
        max_asset_exposure_pct=Decimal("50.00"),
        daily_loss_limit=Decimal("5000.00000000"),
        max_trades_per_minute=10,
        consecutive_loss_threshold=3,
        cooldown_period_seconds=300,
        duplicate_order_window_seconds=10,
        max_price_deviation_pct=Decimal("5.00"),
        max_quote_age_seconds=60,
        is_active=True,
    )

    wallet_repo = MagicMock()
    wallet_repo.get_wallet_by_user_id = AsyncMock(return_value=wallet)
    wallet_repo.get_wallet_for_user_update = AsyncMock(return_value=wallet)
    wallet_repo.update_balance = AsyncMock()

    trading_repo = MagicMock()
    trading_repo.get_asset_by_id = AsyncMock(return_value=asset)
    trading_repo.get_latest_transaction_hash = AsyncMock(return_value=None)
    trading_repo.get_net_holdings = AsyncMock(return_value=Decimal("5.00000000"))
    trading_repo.get_all_net_holdings = AsyncMock(return_value={asset_id: Decimal("0.00000000")})
    trading_repo.get_transaction_by_idempotency_key = AsyncMock(return_value=None)
    trading_repo.create_transaction = AsyncMock()

    risk_repo = MagicMock()
    risk_repo.get_policy_for_user = AsyncMock(return_value=policy)
    risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0.00000000"))
    risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_repo.save_audit_log = AsyncMock()

    market_quote = PriceResponse(
        symbol="BTC",
        price=Decimal("10000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    pricing_service = MagicMock(spec=PricingService)
    pricing_service.get_price = AsyncMock(return_value=market_quote)

    risk_service = RiskGuardianService(
        risk_repo=risk_repo,
        trading_repo=trading_repo,
        pricing_service=pricing_service,
    )
    risk_service.persist_blocked_audit = AsyncMock()

    service = TradingService(
        wallet_repo=wallet_repo,
        trading_repo=trading_repo,
        risk_repo=risk_repo,
        risk_service=risk_service,
        pricing_service=pricing_service,
    )

    session = MagicMock()
    session.in_transaction.return_value = False
    session.begin.return_value = _MockTxContext(session)
    session.rollback = AsyncMock()
    session.flush = AsyncMock()

    return {
        "service": service,
        "risk_service": risk_service,
        "wallet_repo": wallet_repo,
        "trading_repo": trading_repo,
        "risk_repo": risk_repo,
        "pricing_service": pricing_service,
        "session": session,
        "wallet": wallet,
        "asset": asset,
        "user_id": user_id,
        "asset_id": asset_id,
        "policy": policy,
        "market_quote": market_quote,
    }


@pytest.mark.asyncio
async def test_execute_buy_allowed_records_transaction_and_audit(risk_trading_setup):
    setup = risk_trading_setup
    quantity = Decimal("1.00000000")
    price = Decimal("10000.00000000")

    tx = await setup["service"].execute_buy(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=quantity,
        price=price,
        session=setup["session"],
        idempotency_key="idemp-key-1",
    )

    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("10000.00000000")
    assert tx.idempotency_key == "idemp-key-1"

    # Wallet balance deducted
    setup["wallet_repo"].update_balance.assert_awaited_once_with(
        setup["wallet"],
        Decimal("40000.00000000"),
    )
    # Transaction created
    setup["trading_repo"].create_transaction.assert_awaited_once()
    # Audit log saved with ALLOW
    setup["risk_repo"].save_audit_log.assert_awaited_once()
    audit_log = setup["risk_repo"].save_audit_log.await_args[0][0]
    assert audit_log.decision == RiskDecision.ALLOW.value
    assert audit_log.total_notional == Decimal("10000.00000000")


@pytest.mark.asyncio
async def test_execute_buy_favorable_price_reprices_to_market_with_parity(risk_trading_setup):
    setup = risk_trading_setup
    # Submitted BUY price 9,000 is below market price 10,000 -> Favorable fill repriced to 10,000
    quantity = Decimal("1.00000000")
    submitted_price = Decimal("9000.00000000")

    initial_balance = setup["wallet"].balance  # 20,000

    tx = await setup["service"].execute_buy(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=quantity,
        price=submitted_price,
        session=setup["session"],
    )

    # Execution price adjusted to market
    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("10000.00000000")

    # Verify execution-price accounting parity: Delta balance == tx.total_amount
    new_balance = setup["wallet_repo"].update_balance.await_args[0][1]
    assert initial_balance - new_balance == tx.total_amount

    # Verify audit log saved with decision=WARN (price adjusted)
    setup["risk_repo"].save_audit_log.assert_awaited_once()
    audit_log = setup["risk_repo"].save_audit_log.await_args[0][0]
    assert audit_log.decision == RiskDecision.WARN.value
    assert RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value in audit_log.violated_rules


@pytest.mark.asyncio
async def test_execute_buy_stage1_blocked_persists_audit_and_raises(risk_trading_setup):
    setup = risk_trading_setup
    # Submitted notional: 2 * 10,000 = 20,000 > max_order_notional (15,000)
    quantity = Decimal("2.00000000")
    price = Decimal("10000.00000000")

    with pytest.raises(OrderNotionalExceededError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=quantity,
            price=price,
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value
    # Atomic transaction block was never opened
    setup["session"].begin.assert_not_called()
    # Autonomous blocked audit was persisted
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_buy_stage2_blocked_rolls_back_and_persists_blocked_audit(risk_trading_setup):
    setup = risk_trading_setup
    # Set frequency limit reached in Stage 2
    setup["risk_repo"].get_trade_count_in_window = AsyncMock(return_value=10)

    quantity = Decimal("1.00000000")
    price = Decimal("10000.00000000")

    with pytest.raises(TradingFrequencyExceededError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=quantity,
            price=price,
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value
    # Balance was NOT updated
    setup["wallet_repo"].update_balance.assert_not_called()
    # Transaction was NOT created
    setup["trading_repo"].create_transaction.assert_not_called()
    # Session rollback was triggered via context manager exit
    setup["session"].rollback.assert_awaited_once()
    # Post-rollback autonomous audit was persisted
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_allowed_when_daily_loss_limit_exceeded(risk_trading_setup):
    setup = risk_trading_setup
    # Net daily loss is 10,000 > limit of 5,000
    setup["risk_repo"].get_daily_net_realized_loss = AsyncMock(return_value=Decimal("10000.00000000"))

    quantity = Decimal("1.00000000")
    price = Decimal("10000.00000000")

    initial_balance = setup["wallet"].balance

    tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=quantity,
        price=price,
        session=setup["session"],
    )

    assert tx.transaction_type == "SELL"
    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("10000.00000000")

    # Wallet credited
    new_balance = setup["wallet_repo"].update_balance.await_args[0][1]
    assert new_balance - initial_balance == tx.total_amount


@pytest.mark.asyncio
@pytest.mark.parametrize("order_method", ["execute_buy", "execute_sell"])
@pytest.mark.parametrize(
    "quantity,price",
    [
        (Decimal("0"), Decimal("10000.00000000")),
        (Decimal("-1.00000000"), Decimal("10000.00000000")),
        (Decimal("1.00000000"), Decimal("0")),
        (Decimal("1.00000000"), Decimal("-100.00000000")),
        (Decimal("1.123456789"), Decimal("10000.00000000")),  # > 8 decimal places qty
        (Decimal("1.00000000"), Decimal("10000.123456789")),  # > 8 decimal places price
        (Decimal("1.12345"), Decimal("100.12345")),  # product has 10 decimal places
        (Decimal("NaN"), Decimal("10000.00000000")),
        (Decimal("Infinity"), Decimal("10000.00000000")),
        (Decimal("1.00000000"), Decimal("-Infinity")),
        (Decimal("100000000000000000"), Decimal("1.00000000")),  # > 16 whole digits
    ],
)
async def test_risk_guardian_rejects_invalid_amounts_and_precision_for_buy_and_sell(
    risk_trading_setup,
    order_method,
    quantity,
    price,
):
    setup = risk_trading_setup
    method = getattr(setup["service"], order_method)

    with pytest.raises(InvalidTradeAmountError):
        await method(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=quantity,
            price=price,
            session=setup["session"],
        )

    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["risk_repo"].save_audit_log.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("order_method", ["execute_buy", "execute_sell"])
async def test_max_order_notional_blocks_exact_over_limit_for_buy_and_sell(
    risk_trading_setup,
    order_method,
):
    setup = risk_trading_setup
    # policy.max_order_notional = 15,000.00000000; market_quote = 10,000.00000000
    # 1.50000001 * 10,000 = 15,000.00010000 > 15,000 -> BLOCK in Stage 1
    method = getattr(setup["service"], order_method)

    with pytest.raises(OrderNotionalExceededError) as exc_info:
        await method(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.50000001"),
            price=Decimal("10000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value
    setup["session"].begin.assert_not_called()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("order_method", ["execute_buy", "execute_sell"])
async def test_max_order_notional_allows_exact_limit_for_buy_and_sell(
    risk_trading_setup,
    order_method,
):
    setup = risk_trading_setup
    # 1.50000000 * 10,000.00000000 = 15,000.00000000 == max_order_notional
    method = getattr(setup["service"], order_method)

    tx = await method(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.50000000"),
        price=Decimal("10000.00000000"),
        session=setup["session"],
    )

    assert tx.total_amount == Decimal("15000.00000000")
    setup["trading_repo"].create_transaction.assert_awaited_once()
    setup["risk_repo"].save_audit_log.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_favorable_price_reprices_to_market_with_parity_and_warn(
    risk_trading_setup,
):
    setup = risk_trading_setup
    # Market quote = 10,000.00000000; submitted SELL = 10,400.00000000 (favorable, within 5% of market)
    # Execution price must adjust to market_price (10,000.00000000), audit records WARN and requested vs execution
    quantity = Decimal("1.00000000")
    submitted_price = Decimal("10400.00000000")
    initial_balance = setup["wallet"].balance

    tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=quantity,
        price=submitted_price,
        session=setup["session"],
    )

    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("10000.00000000")

    new_balance = setup["wallet_repo"].update_balance.await_args[0][1]
    assert new_balance - initial_balance == tx.total_amount

    setup["risk_repo"].save_audit_log.assert_awaited_once()
    audit_log = setup["risk_repo"].save_audit_log.await_args[0][0]
    assert audit_log.decision == RiskDecision.WARN.value
    assert audit_log.requested_price == submitted_price
    assert audit_log.execution_price == Decimal("10000.00000000")
    assert audit_log.total_notional == Decimal("10000.00000000")
    assert RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value in audit_log.violated_rules
    assert audit_log.risk_metadata["submitted_price"] == str(submitted_price)
    assert audit_log.risk_metadata["execution_price"] == "10000.00000000"


@pytest.mark.asyncio
async def test_execute_buy_adverse_deviation_blocked_with_audit(risk_trading_setup):
    setup = risk_trading_setup
    # Market quote = 10,000; BUY at 10,600 (+6% > 5% limit) -> BLOCK in Stage 1
    with pytest.raises(RiskBlockedError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("10600.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value
    setup["session"].begin.assert_not_called()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("order_method", ["execute_buy", "execute_sell"])
async def test_missing_market_quote_blocks_with_stale_price_error(
    risk_trading_setup,
    order_method,
):
    setup = risk_trading_setup
    setup["pricing_service"].get_price = AsyncMock(return_value=None)
    method = getattr(setup["service"], order_method)

    with pytest.raises(StalePriceError) as exc_info:
        await method(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("10000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.STALE_MARKET_PRICE.value
    setup["session"].begin.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_adverse_deviation_blocked_with_audit(risk_trading_setup):
    setup = risk_trading_setup
    # Market quote = 10,000; SELL at 9,400 (-6% adverse undersell > 5% limit) -> BLOCK in Stage 1
    with pytest.raises(PriceDeviationExceededError) as exc_info:
        await setup["service"].execute_sell(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("9400.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value
    setup["session"].begin.assert_not_called()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_sell_favorable_above_deviation_pct_is_repriced_not_blocked(
    risk_trading_setup,
):
    setup = risk_trading_setup
    # Market quote = 10,000; SELL at 12,000 (+20% favorable, NOT adverse) -> allowed in Stage 1, repriced to 10,000
    submitted_price = Decimal("12000.00000000")
    initial_balance = setup["wallet"].balance

    tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.00000000"),
        price=submitted_price,
        session=setup["session"],
    )

    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("10000.00000000")
    new_balance = setup["wallet_repo"].update_balance.await_args[0][1]
    assert new_balance - initial_balance == tx.total_amount

    audit_log = setup["risk_repo"].save_audit_log.await_args[0][0]
    assert audit_log.decision == RiskDecision.WARN.value
    assert audit_log.requested_price == submitted_price
    assert audit_log.execution_price == Decimal("10000.00000000")
    assert audit_log.risk_metadata["price_adjusted"] is True
    assert RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value in audit_log.violated_rules


@pytest.mark.asyncio
async def test_favorable_buy_repricing_cannot_bypass_max_order_notional(risk_trading_setup):
    setup = risk_trading_setup
    # max_order_notional = 15,000; market quote = 10,000
    # BUY 2.0 @ submitted 7,000 => submitted_notional = 14,000 (<= 15,000, passes Stage 1)
    # Phase 2 reprices BUY to market 10,000 => execution_notional = 20,000 (> 15,000!)
    # Must BLOCK in Stage 2, roll back transaction, and persist BLOCK audit with execution_notional=20,000
    with pytest.raises(OrderNotionalExceededError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("2.00000000"),
            price=Decimal("7000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value
    setup["session"].rollback.assert_awaited_once()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()
    audit_kwargs = setup["risk_service"].persist_blocked_audit.await_args.kwargs
    assert audit_kwargs["submitted_price"] == Decimal("7000.00000000")
    assert audit_kwargs["execution_price"] == Decimal("10000.00000000")
    assert audit_kwargs["total_notional"] == Decimal("20000.00000000")


@pytest.mark.asyncio
async def test_favorable_buy_repricing_propagates_notional_approaching_warning(risk_trading_setup):
    setup = risk_trading_setup
    # max_order_notional = 15,000 (85% warn threshold = 12,750); market quote = 10,000
    # BUY 1.3 @ submitted 9,500 => submitted_notional = 12,350 (< 12,750, Stage 1 ALLOW)
    # Repriced to 10,000 => execution_notional = 13,000 (>= 12,750, WARN!)
    tx = await setup["service"].execute_buy(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.30000000"),
        price=Decimal("9500.00000000"),
        session=setup["session"],
    )

    assert tx.price == Decimal("10000.00000000")
    assert tx.total_amount == Decimal("13000.00000000")
    audit_log = setup["risk_repo"].save_audit_log.await_args[0][0]
    assert audit_log.decision == RiskDecision.WARN.value
    assert RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value in audit_log.violated_rules
    assert RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value in audit_log.violated_rules


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_price", [Decimal("0"), Decimal("-5.00"), Decimal("NaN")])
async def test_invalid_market_quote_price_blocks_cleanly_in_trading_service(
    risk_trading_setup,
    bad_price,
):
    setup = risk_trading_setup
    setup["pricing_service"].get_price = AsyncMock(
        return_value=PriceResponse.model_construct(
            symbol="BTC",
            price=bad_price,
            currency="USD",
            timestamp=datetime.now(timezone.utc),
            source="simulated",
        )
    )

    with pytest.raises(StalePriceError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.STALE_MARKET_PRICE.value
    setup["session"].begin.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_asset_exposure_blocks_cumulative_buy_and_allows_exposure_reducing_sell(
    risk_trading_setup,
):
    setup = risk_trading_setup
    # Wallet = 10,000, max_asset_exposure_pct = 30%, market = 1,000
    setup["policy"].max_asset_exposure_pct = Decimal("30.00")
    setup["pricing_service"].get_price = AsyncMock(
        return_value=PriceResponse(
            symbol="BTC",
            price=Decimal("1000.00000000"),
            currency="USD",
            timestamp=datetime.now(timezone.utc),
            source="simulated",
        )
    )

    # User already holds 2 BTC ($2,000) + $8,000 cash = $10,000 portfolio (20% exposure)
    setup["wallet"].balance = Decimal("8000.00000000")
    setup["trading_repo"].get_all_net_holdings = AsyncMock(
        return_value={setup["asset_id"]: Decimal("2.00000000")}
    )

    # Trying to BUY 2 more BTC ($2,000) -> 40% exposure > 30% -> BLOCK with rollback & audit
    with pytest.raises(AssetExposureExceededError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("2.00000000"),
            price=Decimal("1000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value
    setup["session"].rollback.assert_awaited_once()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()

    # SELL 1 BTC to reduce concentrated exposure succeeds even if asset was heavily concentrated
    setup["trading_repo"].get_all_net_holdings = AsyncMock(
        return_value={setup["asset_id"]: Decimal("9.00000000")}
    )
    setup["trading_repo"].get_net_holdings = AsyncMock(return_value=Decimal("9.00000000"))
    tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.00000000"),
        price=Decimal("1000.00000000"),
        session=setup["session"],
    )
    assert tx.transaction_type == "SELL"
    assert tx.total_amount == Decimal("1000.00000000")


@pytest.mark.asyncio
async def test_asset_exposure_isolates_multiple_users_and_wallets(risk_trading_setup):
    setup = risk_trading_setup
    other_user_id = uuid4()
    other_wallet = MagicMock(spec=Wallet)
    other_wallet.id = uuid4()
    other_wallet.user_id = other_user_id
    other_wallet.balance = Decimal("10000.00000000")
    other_wallet.currency = "USD"

    setup["policy"].max_asset_exposure_pct = Decimal("30.00")
    setup["pricing_service"].get_price = AsyncMock(
        return_value=PriceResponse(
            symbol="BTC",
            price=Decimal("1000.00000000"),
            currency="USD",
            timestamp=datetime.now(timezone.utc),
            source="simulated",
        )
    )

    async def holdings_by_wallet(wallet_id, _session):
        if wallet_id == setup["wallet"].id:
            return {setup["asset_id"]: Decimal("5.00000000")}
        return {}

    setup["trading_repo"].get_all_net_holdings = AsyncMock(side_effect=holdings_by_wallet)
    setup["wallet_repo"].get_wallet_by_user_id = AsyncMock(return_value=other_wallet)
    setup["wallet_repo"].get_wallet_for_user_update = AsyncMock(return_value=other_wallet)

    # Other user buys $2,000 (20% of their $10,000 portfolio) -> unaffected by wallet 1's 5 BTC
    tx = await setup["service"].execute_buy(
        user_id=other_user_id,
        asset_id=setup["asset_id"],
        quantity=Decimal("2.00000000"),
        price=Decimal("1000.00000000"),
        session=setup["session"],
    )
    assert tx.wallet_id == other_wallet.id
    assert tx.total_amount == Decimal("2000.00000000")


@pytest.mark.asyncio
async def test_daily_loss_limit_blocks_buy_with_rollback_while_allowing_sell(risk_trading_setup):
    setup = risk_trading_setup
    # Policy daily_loss_limit = 5,000; realized loss = 5,000
    setup["risk_repo"].get_daily_net_realized_loss = AsyncMock(return_value=Decimal("5000.00000000"))

    with pytest.raises(DailyLossLimitExceededError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("10000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value
    setup["session"].rollback.assert_awaited_once()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["trading_repo"].create_transaction.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()

    # Position-reducing SELL succeeds despite daily loss limit reached
    tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.00000000"),
        price=Decimal("10000.00000000"),
        session=setup["session"],
    )
    assert tx.transaction_type == "SELL"
    assert tx.total_amount == Decimal("10000.00000000")


@pytest.mark.asyncio
async def test_consecutive_loss_cooldown_blocks_buy_allows_sell_and_resumes_after_expiry(
    risk_trading_setup,
):
    setup = risk_trading_setup
    # Policy: threshold=3, cooldown=300s
    latest_close = datetime.now(timezone.utc) - timedelta(seconds=60)
    setup["risk_repo"].get_consecutive_losing_lifecycles = AsyncMock(
        return_value=(3, latest_close)
    )

    with pytest.raises(ConsecutiveLossCooldownActiveError) as exc_info:
        await setup["service"].execute_buy(
            user_id=setup["user_id"],
            asset_id=setup["asset_id"],
            quantity=Decimal("1.00000000"),
            price=Decimal("10000.00000000"),
            session=setup["session"],
        )

    assert exc_info.value.error_code == RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE.value
    setup["session"].rollback.assert_awaited_once()
    setup["wallet_repo"].update_balance.assert_not_called()
    setup["risk_service"].persist_blocked_audit.assert_awaited_once()

    # SELL remains allowed while cooldown is active
    sell_tx = await setup["service"].execute_sell(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.00000000"),
        price=Decimal("10000.00000000"),
        session=setup["session"],
    )
    assert sell_tx.transaction_type == "SELL"

    # Once cooldown expires (closed > 300s ago), BUY succeeds cleanly
    setup["risk_repo"].get_consecutive_losing_lifecycles = AsyncMock(
        return_value=(3, datetime.now(timezone.utc) - timedelta(seconds=301))
    )
    buy_tx = await setup["service"].execute_buy(
        user_id=setup["user_id"],
        asset_id=setup["asset_id"],
        quantity=Decimal("1.00000000"),
        price=Decimal("10000.00000000"),
        session=setup["session"],
    )
    assert buy_tx.transaction_type == "BUY"
    assert buy_tx.total_amount == Decimal("10000.00000000")
