from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.core.exceptions import (
    AssetExposureExceededError,
    ConsecutiveLossCooldownActiveError,
    DailyLossLimitExceededError,
    DuplicateOrderError,
    InvalidTradeAmountError,
    OrderNotionalExceededError,
    PriceDeviationExceededError,
    RiskBlockedError,
    StalePriceError,
    TradingFrequencyExceededError,
)
from src.models import Asset, RiskPolicy, Transaction, Wallet
from src.schemas.pricing import PriceResponse
from src.schemas.risk import (
    RiskDecision,
    RiskEvaluationResult,
    RiskReasonCode,
    RiskViolationDetail,
)
from src.services.risk_guardian_service import DEFAULT_SYSTEM_POLICY, RiskGuardianService
from src.services.trading_service import TradingService


@pytest.fixture
def risk_policy():
    return RiskPolicy(
        is_global=True,
        max_order_notional=Decimal("10000.00000000"),
        max_asset_exposure_pct=Decimal("30.00"),
        daily_loss_limit=Decimal("2000.00000000"),
        max_trades_per_minute=5,
        consecutive_loss_threshold=3,
        cooldown_period_seconds=300,
        duplicate_order_window_seconds=10,
        max_price_deviation_pct=Decimal("5.00"),
        max_quote_age_seconds=60,
        is_active=True,
    )


@pytest.fixture
def mock_asset():
    asset = MagicMock(spec=Asset)
    asset.id = uuid4()
    asset.symbol = "BTC"
    asset.currency = "USD"
    asset.is_active = True
    return asset


@pytest.fixture
def mock_wallet():
    wallet = MagicMock(spec=Wallet)
    wallet.id = uuid4()
    wallet.user_id = uuid4()
    wallet.balance = Decimal("20000.00000000")
    wallet.currency = "USD"
    return wallet


@pytest.fixture
def risk_service():
    mock_risk_repo = MagicMock()
    mock_trading_repo = MagicMock()
    mock_pricing_service = MagicMock()
    return RiskGuardianService(
        risk_repo=mock_risk_repo,
        trading_repo=mock_trading_repo,
        pricing_service=mock_pricing_service,
    )


# ==============================================================================
# 1. Price Resolution & Favorable Repricing Tests
# ==============================================================================


def test_resolve_execution_price_buy_favorable_reprices_to_market(risk_service):
    submitted_price = Decimal("60000.00000000")
    market_price = Decimal("65000.00000000")

    exec_price, warnings = risk_service.resolve_execution_price(
        order_type="BUY",
        submitted_price=submitted_price,
        market_price=market_price,
    )

    assert exec_price == market_price
    assert len(warnings) == 1
    assert warnings[0].reason_code == RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value


def test_resolve_execution_price_buy_at_or_above_market_unchanged(risk_service):
    submitted_price = Decimal("65000.00000000")
    market_price = Decimal("65000.00000000")

    exec_price, warnings = risk_service.resolve_execution_price(
        order_type="BUY",
        submitted_price=submitted_price,
        market_price=market_price,
    )

    assert exec_price == submitted_price
    assert len(warnings) == 0


def test_resolve_execution_price_sell_favorable_reprices_to_market(risk_service):
    submitted_price = Decimal("70000.00000000")
    market_price = Decimal("65000.00000000")

    exec_price, warnings = risk_service.resolve_execution_price(
        order_type="SELL",
        submitted_price=submitted_price,
        market_price=market_price,
    )

    assert exec_price == market_price
    assert len(warnings) == 1
    assert warnings[0].reason_code == RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value


def test_resolve_execution_price_sell_at_or_below_market_unchanged(risk_service):
    submitted_price = Decimal("64000.00000000")
    market_price = Decimal("65000.00000000")

    exec_price, warnings = risk_service.resolve_execution_price(
        order_type="SELL",
        submitted_price=submitted_price,
        market_price=market_price,
    )

    assert exec_price == submitted_price
    assert len(warnings) == 0


# ==============================================================================
# 2. Stage 1: Maximum Order Notional & Boundary Tests (+/- 0.00000001)
# ==============================================================================


def test_stage1_max_order_notional_allow_below_threshold(risk_service, mock_asset, risk_policy):
    user_id = uuid4()
    wallet_id = uuid4()
    # 8,000 is < 85% of 10,000 (8,500)
    notional = Decimal("8000.00000000")
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=user_id,
        wallet_id=wallet_id,
        asset=mock_asset,
        quantity=Decimal("80.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=notional,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.ALLOW
    assert result.is_allowed is True
    assert len(result.violations) == 0
    assert len(result.warnings) == 0


def test_stage1_max_order_notional_warn_approaching_limit(risk_service, mock_asset, risk_policy):
    user_id = uuid4()
    wallet_id = uuid4()
    # 8,500 is exactly 85% of 10,000 -> WARN
    notional = Decimal("8500.00000000")
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=user_id,
        wallet_id=wallet_id,
        asset=mock_asset,
        quantity=Decimal("85.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=notional,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.WARN
    assert result.is_allowed is True
    assert len(result.violations) == 0
    assert len(result.warnings) == 1
    assert result.warnings[0].reason_code == RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value


def test_stage1_max_order_notional_exact_limit_allowed(risk_service, mock_asset, risk_policy):
    user_id = uuid4()
    wallet_id = uuid4()
    # Exactly 10,000.00000000
    notional = Decimal("10000.00000000")
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=user_id,
        wallet_id=wallet_id,
        asset=mock_asset,
        quantity=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=notional,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.WARN  # >= 85% triggers warning but is allowed
    assert result.is_allowed is True
    assert len(result.violations) == 0


def test_stage1_max_order_notional_block_boundary_plus_one_satoshi(risk_service, mock_asset, risk_policy):
    user_id = uuid4()
    wallet_id = uuid4()
    # 10,000.00000001 > 10,000.00000000 -> BLOCK
    notional = Decimal("10000.00000001")
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=user_id,
        wallet_id=wallet_id,
        asset=mock_asset,
        quantity=Decimal("100.00000001"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=notional,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.is_allowed is False
    assert len(result.violations) == 1
    assert result.violations[0].reason_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value


@pytest.mark.parametrize(
    "notional,expected_decision,expected_allowed,expected_code",
    [
        # Well below 85% WARN threshold (8,500.00000000) -> ALLOW
        (Decimal("100.00000000"), RiskDecision.ALLOW, True, None),
        # Immediately below 85% WARN threshold -> ALLOW
        (
            Decimal("8499.99999999"),
            RiskDecision.ALLOW,
            True,
            None,
        ),
        # Exactly at 85% WARN threshold -> WARN
        (
            Decimal("8500.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value,
        ),
        # Immediately above 85% WARN threshold -> WARN
        (
            Decimal("8500.00000001"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value,
        ),
        # Immediately below max limit -> WARN (still allowed)
        (
            Decimal("9999.99999999"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value,
        ),
        # Exactly at max limit -> WARN (allowed by <= max_order_notional policy)
        (
            Decimal("10000.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value,
        ),
        # Immediately above max limit (+0.00000001) -> BLOCK
        (
            Decimal("10000.00000001"),
            RiskDecision.BLOCK,
            False,
            RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value,
        ),
    ],
)
def test_stage1_max_order_notional_exact_boundaries(
    risk_service,
    mock_asset,
    risk_policy,
    notional,
    expected_decision,
    expected_allowed,
    expected_code,
):
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=notional / Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=notional,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == expected_decision
    assert result.is_allowed is expected_allowed
    if expected_code is None:
        assert result.violations == []
        assert result.warnings == []
    elif expected_allowed:
        assert result.violations == []
        assert len(result.warnings) == 1
        assert result.warnings[0].reason_code == expected_code
    else:
        assert len(result.violations) == 1
        assert result.violations[0].reason_code == expected_code


def test_stage1_max_order_notional_very_large_decimal_precision(risk_service, mock_asset):
    large_limit = Decimal("999999999999.99999999")
    large_policy = RiskPolicy(
        is_global=True,
        max_order_notional=large_limit,
        max_asset_exposure_pct=Decimal("30.00"),
        daily_loss_limit=Decimal("10000.00000000"),
        max_trades_per_minute=10,
        consecutive_loss_threshold=3,
        cooldown_period_seconds=300,
        duplicate_order_window_seconds=5,
        max_price_deviation_pct=Decimal("5.00"),
        max_quote_age_seconds=60,
        is_active=True,
    )
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    # Exactly at large limit -> allowed (WARN)
    at_limit = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("10000000.00000000"),
        submitted_price=Decimal("100000.00000000"),
        submitted_notional=large_limit,
        quote=quote,
        policy=large_policy,
    )
    assert at_limit.decision == RiskDecision.WARN
    assert at_limit.is_allowed is True

    # 0.00000001 above large limit -> BLOCK (tests no float rounding loss at 20 digits)
    over_limit = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("10000000.00000000"),
        submitted_price=Decimal("100000.00000000"),
        submitted_notional=large_limit + Decimal("0.00000001"),
        quote=quote,
        policy=large_policy,
    )
    assert over_limit.decision == RiskDecision.BLOCK
    assert over_limit.is_allowed is False
    assert over_limit.violations[0].reason_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value


# ==============================================================================
# 3. Stage 1: Stale Price & Adverse Price Deviation Tests
# ==============================================================================


def test_stage1_missing_quote_blocks(risk_service, mock_asset, risk_policy):
    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        quote=None,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.violations[0].reason_code == RiskReasonCode.STALE_MARKET_PRICE.value


def test_stage1_stale_quote_blocks(risk_service, mock_asset, risk_policy):
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc) - timedelta(seconds=61),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.violations[0].reason_code == RiskReasonCode.STALE_MARKET_PRICE.value


def test_stage1_fresh_quote_allowed(risk_service, mock_asset, risk_policy):
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc) - timedelta(seconds=10),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.ALLOW


def test_stage1_adverse_price_deviation_blocks_when_exceeding_pct(risk_service, mock_asset, risk_policy):
    # Market quote: 100. Submitted BUY price: 106 (+6%, max allowed is 5%)
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("106.00000000"),
        submitted_notional=Decimal("106.00000000"),
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.violations[0].reason_code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value


def test_stage1_adverse_price_deviation_within_threshold_allowed(risk_service, mock_asset, risk_policy):
    # Market quote: 100. Submitted BUY price: 104 (+4%, max allowed is 5%)
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("104.00000000"),
        submitted_notional=Decimal("104.00000000"),
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == RiskDecision.ALLOW


@pytest.mark.parametrize(
    "market_price,submitted_price,expected_decision,expected_allowed",
    [
        # Exact 5.00% threshold -> ALLOW
        (Decimal("100.00000000"), Decimal("105.00000000"), RiskDecision.ALLOW, True),
        # Just below 5.00% threshold -> ALLOW
        (Decimal("100.00000000"), Decimal("104.99999999"), RiskDecision.ALLOW, True),
        # Just above 5.00% threshold -> BLOCK
        (Decimal("100.00000000"), Decimal("105.00000001"), RiskDecision.BLOCK, False),
        # Non-power-of-10 repeating decimal exact 5.00% -> ALLOW
        (Decimal("3.00000000"), Decimal("3.15000000"), RiskDecision.ALLOW, True),
        # Non-power-of-10 repeating decimal 5.000000333...% -> BLOCK (no float/premature rounding)
        (Decimal("3.00000000"), Decimal("3.15000001"), RiskDecision.BLOCK, False),
        # Larger divisor repeating fraction -> BLOCK
        (Decimal("300.00000000"), Decimal("315.00000001"), RiskDecision.BLOCK, False),
    ],
)
def test_stage1_buy_adverse_price_deviation_precision_boundaries(
    risk_service,
    mock_asset,
    risk_policy,
    market_price,
    submitted_price,
    expected_decision,
    expected_allowed,
):
    quote = PriceResponse(
        symbol="BTC",
        price=market_price,
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=submitted_price,
        submitted_notional=submitted_price,
        quote=quote,
        policy=risk_policy,
    )

    assert result.decision == expected_decision
    assert result.is_allowed is expected_allowed
    if not expected_allowed:
        assert len(result.violations) == 1
        assert result.violations[0].reason_code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value
    else:
        assert result.violations == []


def test_stage1_stale_quote_exact_age_boundary(risk_service, mock_asset, risk_policy):
    fixed_now = datetime(2026, 12, 1, 12, 1, 0, tzinfo=timezone.utc)
    # max_quote_age_seconds = 60
    exact_boundary_quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=fixed_now - timedelta(seconds=60),
        source="simulated",
    )
    just_stale_quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=fixed_now - timedelta(seconds=60, microseconds=1),
        source="simulated",
    )

    with patch("src.services.risk_guardian_service.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_now
        allowed_res = risk_service.evaluate_stage1(
            user_id=uuid4(),
            wallet_id=uuid4(),
            asset=mock_asset,
            quantity=Decimal("1.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            quote=exact_boundary_quote,
            policy=risk_policy,
        )
        blocked_res = risk_service.evaluate_stage1(
            user_id=uuid4(),
            wallet_id=uuid4(),
            asset=mock_asset,
            quantity=Decimal("1.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            quote=just_stale_quote,
            policy=risk_policy,
        )

    assert allowed_res.decision == RiskDecision.ALLOW
    assert allowed_res.is_allowed is True
    assert blocked_res.decision == RiskDecision.BLOCK
    assert blocked_res.violations[0].reason_code == RiskReasonCode.STALE_MARKET_PRICE.value


@pytest.mark.parametrize(
    "market_price,submitted_price,expected_decision,expected_allowed",
    [
        # Exact 5.00% below market -> ALLOW
        (Decimal("100.00000000"), Decimal("95.00000000"), RiskDecision.ALLOW, True),
        # Just inside 5.00% below market -> ALLOW
        (Decimal("100.00000000"), Decimal("95.00000001"), RiskDecision.ALLOW, True),
        # Just beyond 5.00% below market -> BLOCK (adverse SELL)
        (Decimal("100.00000000"), Decimal("94.99999999"), RiskDecision.BLOCK, False),
        # Repeating fraction exact 5.00% below market -> ALLOW
        (Decimal("3.00000000"), Decimal("2.85000000"), RiskDecision.ALLOW, True),
        # Repeating fraction > 5.00% below market -> BLOCK
        (Decimal("3.00000000"), Decimal("2.84999999"), RiskDecision.BLOCK, False),
        # Favorable SELL well above market (+20%) must NOT be blocked in Stage 1
        (Decimal("100.00000000"), Decimal("120.00000000"), RiskDecision.ALLOW, True),
    ],
)
def test_stage1_sell_price_deviation_boundaries_and_favorable_passthrough(
    risk_service,
    mock_asset,
    risk_policy,
    market_price,
    submitted_price,
    expected_decision,
    expected_allowed,
):
    quote = PriceResponse(
        symbol="BTC",
        price=market_price,
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=submitted_price,
        submitted_notional=submitted_price,
        quote=quote,
        policy=risk_policy,
        order_type="SELL",
    )

    assert result.decision == expected_decision
    assert result.is_allowed is expected_allowed
    if not expected_allowed:
        assert result.violations[0].reason_code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value
    else:
        assert result.violations == []


@pytest.mark.parametrize(
    "bad_quote_price",
    [Decimal("0"), Decimal("-100.00000000"), Decimal("NaN"), Decimal("Infinity")],
)
def test_stage1_invalid_quote_price_blocks_cleanly_without_math_error(
    risk_service,
    mock_asset,
    risk_policy,
    bad_quote_price,
):
    quote = PriceResponse.model_construct(
        symbol="BTC",
        price=bad_quote_price,
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    result = risk_service.evaluate_stage1(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset=mock_asset,
        quantity=Decimal("1.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        quote=quote,
        policy=risk_policy,
        order_type="BUY",
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.violations[0].reason_code == RiskReasonCode.STALE_MARKET_PRICE.value


@pytest.mark.parametrize(
    "qty,price,notional",
    [
        (Decimal("0"), Decimal("100"), Decimal("100")),
        (Decimal("-1"), Decimal("100"), Decimal("100")),
        (Decimal("1"), Decimal("0"), Decimal("100")),
        (Decimal("1"), Decimal("-100"), Decimal("100")),
        (Decimal("1"), Decimal("100"), Decimal("0")),
        (Decimal("1"), Decimal("100"), Decimal("-100")),
        (Decimal("NaN"), Decimal("100"), Decimal("100")),
        (Decimal("1"), Decimal("Infinity"), Decimal("100")),
        (Decimal("1"), Decimal("100"), Decimal("-Infinity")),
    ],
)
def test_stage1_rejects_non_positive_or_non_finite_inputs(
    risk_service,
    mock_asset,
    risk_policy,
    qty,
    price,
    notional,
):
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    with pytest.raises(InvalidTradeAmountError):
        risk_service.evaluate_stage1(
            user_id=uuid4(),
            wallet_id=uuid4(),
            asset=mock_asset,
            quantity=qty,
            submitted_price=price,
            submitted_notional=notional,
            quote=quote,
            policy=risk_policy,
        )


@pytest.mark.parametrize(
    "submitted_price,market_price",
    [
        (Decimal("0"), Decimal("100")),
        (Decimal("-50"), Decimal("100")),
        (Decimal("100"), Decimal("0")),
        (Decimal("100"), Decimal("-10")),
        (Decimal("NaN"), Decimal("100")),
        (Decimal("100"), Decimal("Infinity")),
    ],
)
def test_resolve_execution_price_rejects_invalid_prices(
    risk_service,
    submitted_price,
    market_price,
):
    with pytest.raises(InvalidTradeAmountError):
        risk_service.resolve_execution_price(
            order_type="BUY",
            submitted_price=submitted_price,
            market_price=market_price,
        )


@pytest.mark.asyncio
async def test_stage2_blocks_when_repricing_pushes_execution_notional_over_max_limit(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("12000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    # Submitted notional was 9,000 (<= 10,000), but repricing adjusted to 12,000 (> 10,000 limit)
    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("12000.00000000"),
        execution_notional=Decimal("12000.00000000"),
        submitted_price=Decimal("9000.00000000"),
        submitted_notional=Decimal("9000.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert result.is_allowed is False
    assert any(v.reason_code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value for v in result.violations)


# ==============================================================================
# 4. Stage 2: Trade Velocity / Frequency Limit Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_stage2_trade_velocity_blocks_at_limit(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    # 5 trades in window, policy limit is 5 trades/min -> BLOCK
    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=5)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_trade_velocity_allows_below_limit(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    # 4 trades in window, limit is 5 -> ALLOW
    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=4)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.is_allowed is True


# ==============================================================================
# 5. Stage 2: Daily Loss Limit Tests (Realized losses, BUY blocked, SELL allowed)
# ==============================================================================


@pytest.mark.asyncio
async def test_stage2_daily_loss_limit_blocks_buy_at_limit(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    # Net daily loss: 2,000 (limit is 2,000) -> BLOCK BUY
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("2000.00000000"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_daily_loss_limit_allows_sell_to_reduce_risk(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    # Net daily loss: 5,000 (exceeds 2,000 limit) -> SELL MUST STILL BE ALLOWED
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("5000.00000000"))

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="SELL",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.ALLOW
    assert result.is_allowed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "daily_loss,expected_decision,expected_allowed,expected_code",
    [
        # 1,599.99999999 (< 80% of 2,000 = 1,600) -> ALLOW
        (Decimal("1599.99999999"), RiskDecision.ALLOW, True, None),
        # 1,600.00000000 (exact 80% WARN threshold) -> WARN
        (
            Decimal("1600.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.DAILY_LOSS_LIMIT_APPROACHING.value,
        ),
        # 1,999.99999999 (just below limit) -> WARN, still allowed
        (
            Decimal("1999.99999999"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.DAILY_LOSS_LIMIT_APPROACHING.value,
        ),
        # 2,000.00000000 (exact limit) -> BLOCK BUY
        (
            Decimal("2000.00000000"),
            RiskDecision.BLOCK,
            False,
            RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value,
        ),
        # 2,000.00000001 (just above limit) -> BLOCK BUY
        (
            Decimal("2000.00000001"),
            RiskDecision.BLOCK,
            False,
            RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value,
        ),
    ],
)
async def test_stage2_daily_loss_limit_exact_and_warn_boundaries(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
    daily_loss,
    expected_decision,
    expected_allowed,
    expected_code,
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=daily_loss)
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == expected_decision
    assert result.is_allowed is expected_allowed
    if expected_code is None:
        assert result.violations == []
        assert result.warnings == []
    elif expected_allowed:
        assert any(w.reason_code == expected_code for w in result.warnings)
    else:
        assert any(v.reason_code == expected_code for v in result.violations)


# ==============================================================================
# 6. Stage 2: Consecutive Loss Cooldown Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_stage2_consecutive_loss_cooldown_blocks_buy_during_cooldown(
    risk_service, mock_wallet, mock_asset, risk_policy
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    # 3 consecutive losses, closed 100 seconds ago (cooldown period is 300s) -> active cooldown
    latest_close = datetime.now(timezone.utc) - timedelta(seconds=100)
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(3, latest_close))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE.value for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_consecutive_loss_cooldown_allows_after_cooldown_expires(
    risk_service, mock_wallet, mock_asset, risk_policy
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    # 3 consecutive losses, but closed 350 seconds ago (> 300s cooldown) -> ALLOW
    latest_close = datetime.now(timezone.utc) - timedelta(seconds=350)
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(3, latest_close))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.is_allowed is True


@pytest.mark.asyncio
async def test_stage2_consecutive_loss_cooldown_exact_threshold_and_expiry_boundaries(
    risk_service, mock_wallet, mock_asset, risk_policy
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    fixed_now = datetime(2026, 12, 2, 12, 10, 0, tzinfo=timezone.utc)
    # risk_policy: consecutive_loss_threshold = 3, cooldown_period_seconds = 300
    with patch("src.services.risk_guardian_service.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_now

        # 2 consecutive losses (< threshold 3) even 1 second ago -> ALLOW
        risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(
            return_value=(2, fixed_now - timedelta(seconds=1))
        )
        res_below_threshold = await risk_service.evaluate_stage2(
            user_id=mock_wallet.user_id,
            wallet=mock_wallet,
            asset=mock_asset,
            order_type="BUY",
            quantity=Decimal("1.00000000"),
            execution_price=Decimal("100.00000000"),
            execution_notional=Decimal("100.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            market_quote=quote,
            policy=risk_policy,
            session=session,
        )
        assert res_below_threshold.is_allowed is True

        # 3 consecutive losses closed 299.999s ago (< 300s) -> BLOCK
        risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(
            return_value=(3, fixed_now - timedelta(seconds=299, milliseconds=999))
        )
        res_active = await risk_service.evaluate_stage2(
            user_id=mock_wallet.user_id,
            wallet=mock_wallet,
            asset=mock_asset,
            order_type="BUY",
            quantity=Decimal("1.00000000"),
            execution_price=Decimal("100.00000000"),
            execution_notional=Decimal("100.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            market_quote=quote,
            policy=risk_policy,
            session=session,
        )
        assert res_active.decision == RiskDecision.BLOCK
        assert any(
            v.reason_code == RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE.value
            for v in res_active.violations
        )

        # 3 consecutive losses closed exactly 300s ago -> Cooldown expired -> ALLOW
        risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(
            return_value=(3, fixed_now - timedelta(seconds=300))
        )
        res_expired = await risk_service.evaluate_stage2(
            user_id=mock_wallet.user_id,
            wallet=mock_wallet,
            asset=mock_asset,
            order_type="BUY",
            quantity=Decimal("1.00000000"),
            execution_price=Decimal("100.00000000"),
            execution_notional=Decimal("100.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            market_quote=quote,
            policy=risk_policy,
            session=session,
        )
        assert res_expired.is_allowed is True

        # Naive latest_close timestamp normalized safely, SELL exempt during active cooldown
        risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(
            return_value=(4, datetime(2026, 12, 2, 12, 9, 0))  # 60s ago, naive
        )
        res_sell = await risk_service.evaluate_stage2(
            user_id=mock_wallet.user_id,
            wallet=mock_wallet,
            asset=mock_asset,
            order_type="SELL",
            quantity=Decimal("1.00000000"),
            execution_price=Decimal("100.00000000"),
            execution_notional=Decimal("100.00000000"),
            submitted_price=Decimal("100.00000000"),
            submitted_notional=Decimal("100.00000000"),
            market_quote=quote,
            policy=risk_policy,
            session=session,
        )
        assert res_sell.is_allowed is True


# ==============================================================================
# 7. Stage 2: Duplicate Order Protection (Idempotency Key & Collision Window)
# ==============================================================================


@pytest.mark.asyncio
async def test_stage2_duplicate_idempotency_key_blocks(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    existing_tx = MagicMock(spec=Transaction)
    risk_service.trading_repo.get_transaction_by_idempotency_key = AsyncMock(return_value=existing_tx)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
        idempotency_key="test-key-123",
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.DUPLICATE_ORDER_DETECTED.value for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_duplicate_window_collision_blocks(risk_service, mock_wallet, mock_asset, risk_policy):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.trading_repo.get_transaction_by_idempotency_key = AsyncMock(return_value=None)
    # Collision in 10s window
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=True)
    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.DUPLICATE_ORDER_DETECTED.value for v in result.violations)


# ==============================================================================
# 8. Stage 2: Maximum Asset Exposure Tests (Post-Trade Valuation)
# ==============================================================================


@pytest.mark.asyncio
async def test_stage2_asset_exposure_blocks_when_post_trade_exceeds_limit(
    risk_service, mock_wallet, mock_asset, risk_policy
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("1000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))

    # Wallet cash: 10,000. Current BTC: 0. Order: 4 BTC @ $1,000 = $4,000
    # Post-trade cash: 6,000. Post-trade BTC: 4,000. Total portfolio: 10,000.
    # Exposure: 4,000 / 10,000 = 40% (policy limit is 30%) -> BLOCK
    mock_wallet.balance = Decimal("10000.00000000")
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={mock_asset.id: Decimal("0")})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("4.00000000"),
        execution_price=Decimal("1000.00000000"),
        execution_notional=Decimal("4000.00000000"),
        submitted_price=Decimal("1000.00000000"),
        submitted_notional=Decimal("4000.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_asset_exposure_allows_when_within_limit(
    risk_service, mock_wallet, mock_asset, risk_policy
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("1000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))

    # Wallet cash: 10,000. Order: 2 BTC @ $1,000 = $2,000
    # Post cash: 8,000. Post BTC: 2,000. Total: 10,000. Exposure: 20% (< 30%) -> ALLOW
    mock_wallet.balance = Decimal("10000.00000000")
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={mock_asset.id: Decimal("0")})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("2.00000000"),
        execution_price=Decimal("1000.00000000"),
        execution_notional=Decimal("2000.00000000"),
        submitted_price=Decimal("1000.00000000"),
        submitted_notional=Decimal("2000.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.is_allowed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "order_notional,expected_decision,expected_allowed,expected_code",
    [
        # 25.00% (< 25.50% WARN threshold) -> ALLOW
        (Decimal("2500.00000000"), RiskDecision.ALLOW, True, None),
        # 25.49% (just below 85% of 30% = 25.50%) -> ALLOW
        (Decimal("2549.00000000"), RiskDecision.ALLOW, True, None),
        # 25.50% (exact 85% WARN threshold) -> WARN
        (
            Decimal("2550.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ASSET_EXPOSURE_APPROACHING_LIMIT.value,
        ),
        # 29.99% (just below 30.00% limit) -> WARN
        (
            Decimal("2999.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ASSET_EXPOSURE_APPROACHING_LIMIT.value,
        ),
        # 30.00% (exact limit) -> WARN (allowed since <= 30.00%)
        (
            Decimal("3000.00000000"),
            RiskDecision.WARN,
            True,
            RiskReasonCode.ASSET_EXPOSURE_APPROACHING_LIMIT.value,
        ),
        # 30.00000001% (just above limit) -> BLOCK
        (
            Decimal("3000.00000001"),
            RiskDecision.BLOCK,
            False,
            RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value,
        ),
    ],
)
async def test_stage2_asset_exposure_exact_and_warn_boundaries(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
    order_notional,
    expected_decision,
    expected_allowed,
    expected_code,
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=order_notional,
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))

    # Total cash stays $10,000 before trade -> post_cash + post_target_val = $10,000
    mock_wallet.balance = Decimal("10000.00000000")
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=order_notional,
        execution_notional=order_notional,
        submitted_price=order_notional,
        submitted_notional=order_notional,
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == expected_decision
    assert result.is_allowed is expected_allowed
    if expected_code is None:
        assert result.violations == []
        assert result.warnings == []
    elif expected_allowed:
        assert any(w.reason_code == expected_code for w in result.warnings)
    else:
        assert any(v.reason_code == expected_code for v in result.violations)


@pytest.mark.asyncio
async def test_stage2_asset_exposure_existing_holdings_plus_multiple_priced_assets(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
):
    session = MagicMock()
    eth_asset = MagicMock(spec=Asset)
    eth_asset.id = uuid4()
    eth_asset.symbol = "ETH"  # DEFAULT_REFERENCE_PRICES["ETH"] = 3500

    # Target BTC quote price = 1,000. Current wallet cash = 5,000.
    # Existing holdings: 1 BTC (valued at 1,000), 1 ETH (valued at 3,500).
    # Order: BUY 2 BTC @ 1,000 = 2,000.
    # Post-trade:
    #   post_cash = 5,000 - 2,000 = 3,000
    #   post_target_val = (1 + 2) * 1,000 = 3,000
    #   other_assets_val = 1 * 3,500 = 3,500
    #   total_portfolio_post = 3,000 + 3,000 + 3,500 = 9,500
    #   exposure_pct = (3,000 / 9,500) * 100 = 31.5789...% > 30% -> BLOCK
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("1000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_wallet.balance = Decimal("5000.00000000")

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(
        return_value={
            mock_asset.id: Decimal("1.00000000"),
            eth_asset.id: Decimal("1.00000000"),
        }
    )
    risk_service.trading_repo.get_asset_by_id = AsyncMock(return_value=eth_asset)

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("2.00000000"),
        execution_price=Decimal("1000.00000000"),
        execution_notional=Decimal("2000.00000000"),
        submitted_price=Decimal("1000.00000000"),
        submitted_notional=Decimal("2000.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value for v in result.violations)
    assert Decimal(result.metadata["post_trade_total_portfolio"]) == Decimal("9500.00000000")


@pytest.mark.asyncio
async def test_stage2_asset_exposure_unpriced_asset_uses_historical_weighted_avg_cost_basis(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
):
    session = MagicMock()
    unpriced_asset = MagicMock(spec=Asset)
    unpriced_asset.id = uuid4()
    unpriced_asset.symbol = "CUSTOM_UNPRICED"

    # Cash = 6,000. Order: BUY 0.05 BTC @ 65,000 = 3,250.
    # Holding 10 units of CUSTOM_UNPRICED with weighted-average cost basis of 400 = 4,000!
    # Post-trade with historical cost basis:
    #   post_cash = 6,000 - 3,250 = 2,750
    #   post_target_val = 3,250
    #   other_assets_val = 10 * 400 = 4,000
    #   total_portfolio_post = 2,750 + 3,250 + 4,000 = 10,000
    #   exposure_pct = 3,250 / 10,000 = 32.50% > 30% -> MUST BLOCK!
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("65000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_wallet.balance = Decimal("6000.00000000")

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.risk_repo.get_asset_average_cost_basis = AsyncMock(
        return_value={unpriced_asset.id: Decimal("400.00000000")}
    )
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(
        return_value={unpriced_asset.id: Decimal("10.00000000")}
    )
    risk_service.trading_repo.get_asset_by_id = AsyncMock(return_value=unpriced_asset)

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("0.05000000"),
        execution_price=Decimal("65000.00000000"),
        execution_notional=Decimal("3250.00000000"),
        submitted_price=Decimal("65000.00000000"),
        submitted_notional=Decimal("3250.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value for v in result.violations)
    assert Decimal(result.metadata["post_trade_total_portfolio"]) == Decimal("10000.00000000")
    assert Decimal(result.metadata["post_trade_exposure_pct"]) == Decimal("32.5")


@pytest.mark.asyncio
async def test_stage2_asset_exposure_zero_and_invalid_wallet_balance_handling(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    risk_service.risk_repo.get_daily_net_realized_loss = AsyncMock(return_value=Decimal("0"))
    risk_service.risk_repo.get_consecutive_losing_lifecycles = AsyncMock(return_value=(0, None))
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(return_value={})

    # Zero cash -> total_portfolio_post = 0 -> exposure_pct defaults to 100% -> BLOCK
    mock_wallet.balance = Decimal("0.00000000")
    res_zero = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="BUY",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("100.00000000"),
        execution_notional=Decimal("100.00000000"),
        submitted_price=Decimal("100.00000000"),
        submitted_notional=Decimal("100.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )
    assert res_zero.decision == RiskDecision.BLOCK
    assert any(v.reason_code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value for v in res_zero.violations)

    # Non-finite or negative wallet balance -> InvalidTradeAmountError
    for bad_bal in [Decimal("-1"), Decimal("NaN")]:
        mock_wallet.balance = bad_bal
        with pytest.raises(InvalidTradeAmountError):
            await risk_service.evaluate_stage2(
                user_id=mock_wallet.user_id,
                wallet=mock_wallet,
                asset=mock_asset,
                order_type="BUY",
                quantity=Decimal("1.00000000"),
                execution_price=Decimal("100.00000000"),
                execution_notional=Decimal("100.00000000"),
                submitted_price=Decimal("100.00000000"),
                submitted_notional=Decimal("100.00000000"),
                market_quote=quote,
                policy=risk_policy,
                session=session,
            )


@pytest.mark.asyncio
async def test_stage2_asset_exposure_sell_order_allowed_when_reducing_exposure(
    risk_service,
    mock_wallet,
    mock_asset,
    risk_policy,
):
    session = MagicMock()
    quote = PriceResponse(
        symbol="BTC",
        price=Decimal("5000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )

    risk_service.risk_repo.get_trade_count_in_window = AsyncMock(return_value=0)
    risk_service.risk_repo.check_duplicate_order = AsyncMock(return_value=False)
    mock_wallet.balance = Decimal("1000.00000000")
    risk_service.trading_repo.get_all_net_holdings = AsyncMock(
        return_value={mock_asset.id: Decimal("10.00000000")}
    )

    result = await risk_service.evaluate_stage2(
        user_id=mock_wallet.user_id,
        wallet=mock_wallet,
        asset=mock_asset,
        order_type="SELL",
        quantity=Decimal("1.00000000"),
        execution_price=Decimal("5000.00000000"),
        execution_notional=Decimal("5000.00000000"),
        submitted_price=Decimal("5000.00000000"),
        submitted_notional=Decimal("5000.00000000"),
        market_quote=quote,
        policy=risk_policy,
        session=session,
    )

    assert result.decision == RiskDecision.ALLOW
    assert result.is_allowed is True


# ==============================================================================
# 9. Exception Conversion Tests
# ==============================================================================


def test_to_exception_mappings(risk_service):
    # Test each reason code converts to proper typed exception
    mappings = [
        (RiskReasonCode.ORDER_NOTIONAL_EXCEEDED, OrderNotionalExceededError),
        (RiskReasonCode.ASSET_EXPOSURE_EXCEEDED, AssetExposureExceededError),
        (RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED, DailyLossLimitExceededError),
        (RiskReasonCode.TRADING_FREQUENCY_EXCEEDED, TradingFrequencyExceededError),
        (RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE, ConsecutiveLossCooldownActiveError),
        (RiskReasonCode.DUPLICATE_ORDER_DETECTED, DuplicateOrderError),
        (RiskReasonCode.STALE_MARKET_PRICE, StalePriceError),
        (RiskReasonCode.PRICE_DEVIATION_EXCEEDED, PriceDeviationExceededError),
    ]

    for reason, expected_cls in mappings:
        result = RiskEvaluationResult(
            decision=RiskDecision.BLOCK,
            is_allowed=False,
            violations=[
                RiskViolationDetail(
                    rule_name="TestRule",
                    reason_code=reason.value,
                    message=f"Test message for {reason.value}",
                )
            ],
            warnings=[],
            execution_price=Decimal("100"),
            execution_notional=Decimal("100"),
            metadata={"test_key": "test_val"},
        )

        exc = risk_service.to_exception(result)
        assert isinstance(exc, expected_cls)
        assert exc.error_code == reason.value
        assert exc.risk_metadata == {"test_key": "test_val"}
        assert exc.violations == [reason.value]
