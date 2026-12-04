from uuid import uuid4
from decimal import Decimal

from src.core.exceptions import (
    AssetExposureExceededError,
    AssetInactiveError,
    AssetNotFoundError,
    ConsecutiveLossCooldownActiveError,
    CurrencyMismatchError,
    DailyLossLimitExceededError,
    DuplicateOrderError,
    InsufficientFundsError,
    InsufficientHoldingsError,
    InvalidTradeAmountError,
    OrderNotionalExceededError,
    PriceDeviationExceededError,
    RiskBlockedError,
    RiskGuardianException,
    StalePriceError,
    TradingEngineException,
    TradingFrequencyExceededError,
    WalletNotFoundError,
)


def test_wallet_not_found_error():
    user_id = uuid4()
    error = WalletNotFoundError(user_id)

    assert isinstance(error, TradingEngineException)
    assert error.error_code == "WALLET_NOT_FOUND"
    assert error.user_id == user_id


def test_asset_not_found_error():
    asset_id = uuid4()
    error = AssetNotFoundError(asset_id)

    assert error.error_code == "ASSET_NOT_FOUND"
    assert error.asset_id == asset_id


def test_asset_inactive_error():
    error = AssetInactiveError("AAPL")

    assert error.error_code == "ASSET_INACTIVE"
    assert error.symbol == "AAPL"


def test_insufficient_funds_error():
    error = InsufficientFundsError(
        available=Decimal("50.00"),
        required=Decimal("100.00"),
    )

    assert error.error_code == "INSUFFICIENT_FUNDS"
    assert error.available == Decimal("50.00")
    assert error.required == Decimal("100.00")


def test_insufficient_holdings_error():
    error = InsufficientHoldingsError(
        available=Decimal("5"),
        requested=Decimal("10"),
    )

    assert error.error_code == "INSUFFICIENT_HOLDINGS"
    assert error.available == Decimal("5")
    assert error.requested == Decimal("10")


def test_currency_mismatch_error():
    error = CurrencyMismatchError("USD", "EUR")

    assert error.error_code == "CURRENCY_MISMATCH"
    assert error.wallet_currency == "USD"
    assert error.asset_currency == "EUR"


def test_invalid_trade_amount_error():
    error = InvalidTradeAmountError("Invalid decimal precision.")

    assert error.error_code == "INVALID_TRADE_AMOUNT"
    assert error.message == "Invalid decimal precision."


def test_base_exception_preserves_message_and_code():
    error = TradingEngineException("Test error", "TEST_ERROR")

    assert str(error) == "Test error"
    assert error.message == "Test error"
    assert error.error_code == "TEST_ERROR"


def test_risk_guardian_exceptions():
    base_err = RiskGuardianException("Risk check failure", "RISK_ERROR")
    assert isinstance(base_err, TradingEngineException)
    assert base_err.error_code == "RISK_ERROR"

    blocked_err = RiskBlockedError(
        message="Order blocked by risk check.",
        violations=["ORDER_NOTIONAL_EXCEEDED"],
        risk_metadata={"notional": "60000"},
    )
    assert isinstance(blocked_err, RiskGuardianException)
    assert blocked_err.error_code == "RISK_ORDER_BLOCKED"
    assert blocked_err.violations == ["ORDER_NOTIONAL_EXCEEDED"]
    assert blocked_err.risk_metadata == {"notional": "60000"}

    notional_err = OrderNotionalExceededError()
    assert isinstance(notional_err, RiskBlockedError)
    assert notional_err.error_code == "ORDER_NOTIONAL_EXCEEDED"

    exposure_err = AssetExposureExceededError()
    assert isinstance(exposure_err, RiskBlockedError)
    assert exposure_err.error_code == "ASSET_EXPOSURE_EXCEEDED"

    daily_loss_err = DailyLossLimitExceededError()
    assert isinstance(daily_loss_err, RiskBlockedError)
    assert daily_loss_err.error_code == "DAILY_LOSS_LIMIT_EXCEEDED"

    velocity_err = TradingFrequencyExceededError()
    assert isinstance(velocity_err, RiskBlockedError)
    assert velocity_err.error_code == "TRADING_FREQUENCY_EXCEEDED"

    cooldown_err = ConsecutiveLossCooldownActiveError()
    assert isinstance(cooldown_err, RiskBlockedError)
    assert cooldown_err.error_code == "CONSECUTIVE_LOSS_COOLDOWN_ACTIVE"

    duplicate_err = DuplicateOrderError()
    assert isinstance(duplicate_err, RiskBlockedError)
    assert duplicate_err.error_code == "DUPLICATE_ORDER_DETECTED"

    stale_price_err = StalePriceError()
    assert isinstance(stale_price_err, RiskBlockedError)
    assert stale_price_err.error_code == "STALE_MARKET_PRICE"

    deviation_err = PriceDeviationExceededError()
    assert isinstance(deviation_err, RiskBlockedError)
    assert deviation_err.error_code == "PRICE_DEVIATION_EXCEEDED"
