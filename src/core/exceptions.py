from uuid import UUID

from decimal import Decimal


class TradingEngineException(Exception):
    """Base exception for trading engine business rule violations."""

    def __init__(self, message: str, error_code: str):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class WalletNotFoundError(TradingEngineException):
    def __init__(self, user_id: UUID):
        super().__init__(
            message="User trading wallet not found.",
            error_code="WALLET_NOT_FOUND",
        )
        self.user_id = user_id


class AssetNotFoundError(TradingEngineException):
    def __init__(self, asset_id: UUID):
        super().__init__(
            message="The specified tradable asset does not exist.",
            error_code="ASSET_NOT_FOUND",
        )
        self.asset_id = asset_id


class AssetInactiveError(TradingEngineException):
    def __init__(self, symbol: str):
        super().__init__(
            message=f"Asset {symbol} is inactive and cannot be traded.",
            error_code="ASSET_INACTIVE",
        )
        self.symbol = symbol


class InsufficientFundsError(TradingEngineException):
    def __init__(self, available: Decimal, required: Decimal):
        super().__init__(
            message="Insufficient wallet balance to execute this buy order.",
            error_code="INSUFFICIENT_FUNDS",
        )
        self.available = available
        self.required = required


class InsufficientHoldingsError(TradingEngineException):
    def __init__(self, available: Decimal, requested: Decimal):
        super().__init__(
            message="Insufficient asset holdings to execute this sell order.",
            error_code="INSUFFICIENT_HOLDINGS",
        )
        self.available = available
        self.requested = requested


class CurrencyMismatchError(TradingEngineException):
    def __init__(self, wallet_currency: str, asset_currency: str):
        super().__init__(
            message="Wallet and asset currencies must match.",
            error_code="CURRENCY_MISMATCH",
        )
        self.wallet_currency = wallet_currency
        self.asset_currency = asset_currency


class InvalidTradeAmountError(TradingEngineException):
    def __init__(self, message: str):
        super().__init__(
            message=message,
            error_code="INVALID_TRADE_AMOUNT",
        )


class TransactionNotFoundError(TradingEngineException):
    def __init__(self, transaction_id: UUID):
        super().__init__(
            message=f"Transaction with ID {transaction_id} not found.",
            error_code="TRANSACTION_NOT_FOUND",
        )
        self.transaction_id = transaction_id


class RiskGuardianException(TradingEngineException):
    """Base exception for Risk Guardian policy evaluation violations."""

    def __init__(
        self,
        message: str,
        error_code: str = "RISK_POLICY_VIOLATION",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(message=message, error_code=error_code)
        self.violations = violations or []
        self.risk_metadata = risk_metadata or {}


class RiskBlockedError(RiskGuardianException):
    """Raised when an order is blocked by one or more Risk Guardian rules."""

    def __init__(
        self,
        message: str = "Trade blocked by Risk Guardian policy.",
        error_code: str = "RISK_ORDER_BLOCKED",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code=error_code,
            violations=violations,
            risk_metadata=risk_metadata,
        )


class OrderNotionalExceededError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Order notional exceeds the configured maximum limit.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="ORDER_NOTIONAL_EXCEEDED",
            violations=violations or ["ORDER_NOTIONAL_EXCEEDED"],
            risk_metadata=risk_metadata,
        )


class AssetExposureExceededError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Projected post-trade asset exposure exceeds the permitted limit.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="ASSET_EXPOSURE_EXCEEDED",
            violations=violations or ["ASSET_EXPOSURE_EXCEEDED"],
            risk_metadata=risk_metadata,
        )


class DailyLossLimitExceededError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Daily net realized loss limit reached. New BUY orders are blocked.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="DAILY_LOSS_LIMIT_EXCEEDED",
            violations=violations or ["DAILY_LOSS_LIMIT_EXCEEDED"],
            risk_metadata=risk_metadata,
        )


class TradingFrequencyExceededError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Maximum trading frequency limit reached for the current time window.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="TRADING_FREQUENCY_EXCEEDED",
            violations=violations or ["TRADING_FREQUENCY_EXCEEDED"],
            risk_metadata=risk_metadata,
        )


class ConsecutiveLossCooldownActiveError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Consecutive loss cooldown is active. New BUY orders are temporarily blocked.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="CONSECUTIVE_LOSS_COOLDOWN_ACTIVE",
            violations=violations or ["CONSECUTIVE_LOSS_COOLDOWN_ACTIVE"],
            risk_metadata=risk_metadata,
        )


class DuplicateOrderError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Duplicate order execution detected.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="DUPLICATE_ORDER_DETECTED",
            violations=violations or ["DUPLICATE_ORDER_DETECTED"],
            risk_metadata=risk_metadata,
        )


class StalePriceError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Market quote is stale or unavailable. Trading is temporarily blocked.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="STALE_MARKET_PRICE",
            violations=violations or ["STALE_MARKET_PRICE"],
            risk_metadata=risk_metadata,
        )


class PriceDeviationExceededError(RiskBlockedError):
    def __init__(
        self,
        message: str = "Order price deviates adversely beyond the permitted market price limit.",
        violations: list[str] | None = None,
        risk_metadata: dict | None = None,
    ) -> None:
        super().__init__(
            message=message,
            error_code="PRICE_DEVIATION_EXCEEDED",
            violations=violations or ["PRICE_DEVIATION_EXCEEDED"],
            risk_metadata=risk_metadata,
        )


class ProofOfTradeError(TradingEngineException):
    """Base exception for Proof-of-Trade checkpointing and verification errors."""

    def __init__(
        self,
        message: str,
        error_code: str = "PROOF_OF_TRADE_ERROR",
    ) -> None:
        super().__init__(message=message, error_code=error_code)


class ProofSigningConfigurationError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "Proof-of-Trade Ed25519 signing key configuration is missing or invalid.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="PROOF_SIGNING_CONFIG_ERROR",
        )


class ProofSignatureVerificationError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "Proof-of-Trade checkpoint signature verification failed.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="PROOF_SIGNATURE_INVALID",
        )


class InvalidCheckpointSequenceError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "Checkpoint sequence number must advance strictly in sequential order.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="INVALID_CHECKPOINT_SEQUENCE",
        )


class DuplicateCheckpointError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "A checkpoint already exists for this wallet and sequence number.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="DUPLICATE_CHECKPOINT",
        )


class CheckpointIntegrityError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "Wallet ledger integrity check failed; cannot issue checkpoint.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="CHECKPOINT_INTEGRITY_ERROR",
        )


class EmptyCheckpointRangeError(ProofOfTradeError):
    def __init__(
        self,
        message: str = "No new verified transactions are available to checkpoint.",
    ) -> None:
        super().__init__(
            message=message,
            error_code="EMPTY_CHECKPOINT_RANGE",
        )
