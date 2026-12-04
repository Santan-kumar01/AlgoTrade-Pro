from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import AsyncSessionLocal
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
from src.models import Asset, RiskAuditLog, RiskPolicy, Wallet
from src.repositories.risk_repository import RiskRepository
from src.repositories.trading_repository import TradingRepository
from src.schemas.pricing import PriceResponse
from src.schemas.risk import (
    RiskDecision,
    RiskEvaluationResult,
    RiskReasonCode,
    RiskViolationDetail,
)
from src.services.pricing_service import DEFAULT_REFERENCE_PRICES, PricingService

logger = logging.getLogger(__name__)

ZERO = Decimal("0")
HUNDRED = Decimal("100")

@dataclass(frozen=True, slots=True)
class RiskPolicySnapshot:
    max_order_notional: Decimal
    max_asset_exposure_pct: Decimal
    daily_loss_limit: Decimal
    max_trades_per_minute: int
    consecutive_loss_threshold: int
    cooldown_period_seconds: int
    duplicate_order_window_seconds: int
    max_price_deviation_pct: Decimal
    max_quote_age_seconds: int
    is_active: bool
    is_global: bool


# Immutable default system policy if none exists in database
DEFAULT_SYSTEM_POLICY = RiskPolicy(
    is_global=True,
    max_order_notional=Decimal("50000.00000000"),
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


class RiskGuardianService:
    """Pre-trade risk management engine evaluating financial limits and market protections."""

    def __init__(
        self,
        risk_repo: RiskRepository | None = None,
        trading_repo: TradingRepository | None = None,
        pricing_service: PricingService | None = None,
        audit_session_factory: Any | None = None,
    ) -> None:
        self.risk_repo = risk_repo or RiskRepository()
        self.trading_repo = trading_repo or TradingRepository()
        self.pricing_service = pricing_service or PricingService()
        self.audit_session_factory = (
            audit_session_factory
            if audit_session_factory is not None
            else AsyncSessionLocal
        )

    @staticmethod
    def snapshot_policy(
        policy: RiskPolicy | RiskPolicySnapshot | None,
    ) -> RiskPolicySnapshot:
        if isinstance(policy, RiskPolicySnapshot):
            return policy

        effective_policy = (
            policy if policy is not None else DEFAULT_SYSTEM_POLICY
        )
        return RiskPolicySnapshot(
            max_order_notional=effective_policy.max_order_notional,
            max_asset_exposure_pct=effective_policy.max_asset_exposure_pct,
            daily_loss_limit=effective_policy.daily_loss_limit,
            max_trades_per_minute=effective_policy.max_trades_per_minute,
            consecutive_loss_threshold=effective_policy.consecutive_loss_threshold,
            cooldown_period_seconds=effective_policy.cooldown_period_seconds,
            duplicate_order_window_seconds=effective_policy.duplicate_order_window_seconds,
            max_price_deviation_pct=effective_policy.max_price_deviation_pct,
            max_quote_age_seconds=effective_policy.max_quote_age_seconds,
            is_active=effective_policy.is_active,
            is_global=effective_policy.is_global,
        )

    @staticmethod
    def _effective_policy(
        policy: RiskPolicy | RiskPolicySnapshot | None,
    ) -> RiskPolicySnapshot:
        return RiskGuardianService.snapshot_policy(policy)

    @staticmethod
    def _normalize_order_type(order_type: str) -> str:
        normalized = order_type.upper()
        if normalized not in {"BUY", "SELL"}:
            raise ValueError(f"Unsupported order_type: {order_type!r}. Expected 'BUY' or 'SELL'.")
        return normalized

    @staticmethod
    def _validate_positive_decimal(value: Any, field_name: str) -> Decimal:
        if not isinstance(value, Decimal) or not value.is_finite() or value <= ZERO:
            raise InvalidTradeAmountError(
                f"{field_name} must be a finite positive Decimal value."
            )
        return value

    @staticmethod
    def _evaluate_order_notional(
        notional: Decimal,
        max_order_notional: Decimal,
        label: str = "Order notional",
    ) -> tuple[list[RiskViolationDetail], list[RiskViolationDetail]]:
        violations: list[RiskViolationDetail] = []
        warnings: list[RiskViolationDetail] = []

        with localcontext() as context:
            context.prec = 60
            warn_threshold = max_order_notional * Decimal("0.85")

        if notional > max_order_notional:
            violations.append(
                RiskViolationDetail(
                    rule_name="MaxOrderNotional",
                    reason_code=RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value,
                    message=(
                        f"{label} {notional} exceeds maximum permitted limit "
                        f"{max_order_notional}."
                    ),
                    threshold=max_order_notional,
                    actual_value=notional,
                )
            )
        elif notional >= warn_threshold:
            warnings.append(
                RiskViolationDetail(
                    rule_name="MaxOrderNotional",
                    reason_code=RiskReasonCode.ORDER_NOTIONAL_APPROACHING_LIMIT.value,
                    message="Order notional is approaching the configured maximum limit.",
                    threshold=max_order_notional,
                    actual_value=notional,
                )
            )

        return violations, warnings

    def resolve_execution_price(
        self,
        order_type: str,
        submitted_price: Decimal,
        market_price: Decimal,
    ) -> tuple[Decimal, list[RiskViolationDetail]]:
        """Resolve final execution price with favorable-price repricing and warnings.

        - If BUY submitted_price < market_price: repriced to market_price (favorable fill).
        - If SELL submitted_price > market_price: repriced to market_price (favorable fill).
        - Otherwise returns submitted_price unchanged.
        """
        normalized_order_type = self._normalize_order_type(order_type)
        self._validate_positive_decimal(submitted_price, "Submitted price")
        self._validate_positive_decimal(market_price, "Market price")

        warnings: list[RiskViolationDetail] = []
        execution_price = submitted_price

        if normalized_order_type == "BUY" and submitted_price < market_price:
            execution_price = market_price
            warnings.append(
                RiskViolationDetail(
                    rule_name="PriceDeviation",
                    reason_code=RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value,
                    message=(
                        f"Submitted BUY price {submitted_price} is below current market {market_price}. "
                        f"Adjusted execution price to market quote."
                    ),
                    threshold=market_price,
                    actual_value=submitted_price,
                )
            )
        elif normalized_order_type == "SELL" and submitted_price > market_price:
            execution_price = market_price
            warnings.append(
                RiskViolationDetail(
                    rule_name="PriceDeviation",
                    reason_code=RiskReasonCode.FAVORABLE_PRICE_ADJUSTED_TO_MARKET.value,
                    message=(
                        f"Submitted SELL price {submitted_price} is above current market {market_price}. "
                        f"Adjusted execution price to market quote."
                    ),
                    threshold=market_price,
                    actual_value=submitted_price,
                )
            )

        return execution_price, warnings

    def evaluate_stage1(
        self,
        user_id: UUID,
        wallet_id: UUID,
        asset: Asset | None,
        quantity: Decimal,
        submitted_price: Decimal,
        submitted_notional: Decimal,
        quote: PriceResponse | None,
        policy: RiskPolicy | RiskPolicySnapshot | None = None,
        order_type: str = "BUY",
        asset_id: UUID | None = None,
        asset_symbol: str | None = None,
    ) -> RiskEvaluationResult:
        """Stage 1: Pre-lock validation outside of database transactions.

        Evaluates:
        1. Maximum Order Notional (using submitted notional)
        2. Stale / Invalid Market Quote (quote age & finite positive price)
        3. Adverse Price Deviation (overpaying on BUY or underselling on SELL)
        """
        if asset is None:
            if asset_id is None or asset_symbol is None:
                raise ValueError(
                    "asset_id and asset_symbol are required when asset is None."
                )
            resolved_asset_id = asset_id
            resolved_asset_symbol = asset_symbol
        else:
            resolved_asset_id = asset_id if asset_id is not None else asset.id
            resolved_asset_symbol = (
                asset_symbol if asset_symbol is not None else asset.symbol
            )

        normalized_order_type = self._normalize_order_type(order_type)
        self._validate_positive_decimal(quantity, "Quantity")
        self._validate_positive_decimal(submitted_price, "Submitted price")
        self._validate_positive_decimal(submitted_notional, "Submitted notional")

        eff_policy = self._effective_policy(policy)
        violations: list[RiskViolationDetail] = []
        warnings: list[RiskViolationDetail] = []
        metadata: dict[str, Any] = {
            "user_id": str(user_id),
            "wallet_id": str(wallet_id),
            "asset_id": str(resolved_asset_id),
            "symbol": resolved_asset_symbol,
            "order_type": normalized_order_type,
            "submitted_price": str(submitted_price),
            "submitted_notional": str(submitted_notional),
        }

        # ----------------------------------------------------------------------
        # 1. Maximum Order Notional Check
        # ----------------------------------------------------------------------
        notional_violations, notional_warnings = self._evaluate_order_notional(
            notional=submitted_notional,
            max_order_notional=eff_policy.max_order_notional,
            label="Order notional",
        )
        violations.extend(notional_violations)
        warnings.extend(notional_warnings)

        # ----------------------------------------------------------------------
        # 2. Market Quote Staleness, Validity & Adverse Price Deviation Check
        # ----------------------------------------------------------------------
        if quote is None:
            violations.append(
                RiskViolationDetail(
                    rule_name="StalePrice",
                    reason_code=RiskReasonCode.STALE_MARKET_PRICE.value,
                    message=f"No market price quote available for symbol {resolved_asset_symbol}.",
                )
            )
        else:
            now_utc = datetime.now(timezone.utc)
            quote_ts = quote.timestamp
            if quote_ts.tzinfo is None:
                quote_ts = quote_ts.replace(tzinfo=timezone.utc)
            quote_age = (now_utc - quote_ts).total_seconds()
            metadata["quote_price"] = str(quote.price)
            metadata["quote_age_seconds"] = quote_age
            metadata["quote_source"] = quote.source

            if quote_age > eff_policy.max_quote_age_seconds:
                violations.append(
                    RiskViolationDetail(
                        rule_name="StalePrice",
                        reason_code=RiskReasonCode.STALE_MARKET_PRICE.value,
                        message=(
                            f"Market quote for {resolved_asset_symbol} is stale ({quote_age:.1f}s old, "
                            f"limit: {eff_policy.max_quote_age_seconds}s)."
                        ),
                        threshold=eff_policy.max_quote_age_seconds,
                        actual_value=Decimal(str(round(quote_age, 2))),
                    )
                )

            market_price = quote.price
            if (
                not isinstance(market_price, Decimal)
                or not market_price.is_finite()
                or market_price <= ZERO
            ):
                violations.append(
                    RiskViolationDetail(
                        rule_name="StalePrice",
                        reason_code=RiskReasonCode.STALE_MARKET_PRICE.value,
                        message=f"Invalid market price quote for symbol {resolved_asset_symbol}.",
                    )
                )
            else:
                # Check adverse deviation directionally by order_type
                with localcontext() as context:
                    context.prec = 60
                    adverse_dev: Decimal | None = None
                    if normalized_order_type == "BUY" and submitted_price > market_price:
                        adverse_dev = ((submitted_price - market_price) / market_price) * HUNDRED
                        dev_msg = (
                            f"BUY price {submitted_price} exceeds market quote {market_price} "
                            f"by {adverse_dev:.2f}% (limit: {eff_policy.max_price_deviation_pct}%)."
                        )
                    elif normalized_order_type == "SELL" and submitted_price < market_price:
                        adverse_dev = ((market_price - submitted_price) / market_price) * HUNDRED
                        dev_msg = (
                            f"SELL price {submitted_price} is below market quote {market_price} "
                            f"by {adverse_dev:.2f}% (limit: {eff_policy.max_price_deviation_pct}%)."
                        )

                    if adverse_dev is not None:
                        metadata["adverse_deviation_pct"] = str(adverse_dev)
                        if adverse_dev > eff_policy.max_price_deviation_pct:
                            violations.append(
                                RiskViolationDetail(
                                    rule_name="PriceDeviation",
                                    reason_code=RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value,
                                    message=dev_msg,
                                    threshold=eff_policy.max_price_deviation_pct,
                                    actual_value=adverse_dev,
                                )
                            )

        decision = RiskDecision.BLOCK if violations else (RiskDecision.WARN if warnings else RiskDecision.ALLOW)
        return RiskEvaluationResult(
            decision=decision,
            is_allowed=decision != RiskDecision.BLOCK,
            violations=violations,
            warnings=warnings,
            execution_price=submitted_price,
            execution_notional=submitted_notional,
            metadata=metadata,
        )

    async def evaluate_stage2(
        self,
        user_id: UUID,
        wallet: Wallet,
        asset: Asset,
        order_type: str,
        quantity: Decimal,
        execution_price: Decimal,
        execution_notional: Decimal,
        submitted_price: Decimal,
        submitted_notional: Decimal,
        market_quote: PriceResponse,
        policy: RiskPolicy | RiskPolicySnapshot | None,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> RiskEvaluationResult:
        """Stage 2: Post-lock validation under wallet FOR UPDATE serialization.

        Evaluates:
        0. Effective Execution Order Notional (prevents repricing from bypassing max notional)
        1. Duplicate Order Identity (idempotency key & window collision)
        2. Trade Velocity / Frequency (rolling 60s window)
        3. Daily Loss Limit (net realized loss for UTC calendar day)
        4. Consecutive Loss Cooldown (completed position lifecycles)
        5. Maximum Asset Exposure (post-trade concentration)
        """
        normalized_order_type = self._normalize_order_type(order_type)
        self._validate_positive_decimal(quantity, "Quantity")
        self._validate_positive_decimal(execution_price, "Execution price")
        self._validate_positive_decimal(execution_notional, "Execution notional")
        self._validate_positive_decimal(submitted_price, "Submitted price")
        self._validate_positive_decimal(submitted_notional, "Submitted notional")

        eff_policy = self._effective_policy(policy)
        violations: list[RiskViolationDetail] = []
        warnings: list[RiskViolationDetail] = []
        now_utc = datetime.now(timezone.utc)
        start_of_today_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

        metadata: dict[str, Any] = {
            "user_id": str(user_id),
            "wallet_id": str(wallet.id),
            "asset_id": str(asset.id),
            "order_type": normalized_order_type,
            "quantity": str(quantity),
            "submitted_price": str(submitted_price),
            "submitted_notional": str(submitted_notional),
            "execution_price": str(execution_price),
            "execution_notional": str(execution_notional),
            "market_quote_price": str(market_quote.price),
            "idempotency_key": idempotency_key,
        }

        # ----------------------------------------------------------------------
        # 0. Post-Repricing Maximum Order Notional Check
        # ----------------------------------------------------------------------
        notional_violations, notional_warnings = self._evaluate_order_notional(
            notional=execution_notional,
            max_order_notional=eff_policy.max_order_notional,
            label="Execution order notional",
        )
        violations.extend(notional_violations)
        warnings.extend(notional_warnings)

        # ----------------------------------------------------------------------
        # 1. Duplicate Order Identity Check
        # ----------------------------------------------------------------------
        if idempotency_key:
            existing_tx = await self.trading_repo.get_transaction_by_idempotency_key(
                wallet.id, idempotency_key, session
            )
            if existing_tx is not None:
                violations.append(
                    RiskViolationDetail(
                        rule_name="DuplicateOrder",
                        reason_code=RiskReasonCode.DUPLICATE_ORDER_DETECTED.value,
                        message=f"Duplicate order detected with idempotency key: {idempotency_key}.",
                    )
                )

        if eff_policy.duplicate_order_window_seconds > 0:
            is_dup = await self.risk_repo.check_duplicate_order(
                wallet_id=wallet.id,
                asset_id=asset.id,
                order_type=normalized_order_type,
                quantity=quantity,
                price=execution_price,
                window_seconds=eff_policy.duplicate_order_window_seconds,
                session=session,
            )
            if is_dup:
                violations.append(
                    RiskViolationDetail(
                        rule_name="DuplicateOrder",
                        reason_code=RiskReasonCode.DUPLICATE_ORDER_DETECTED.value,
                        message=(
                            f"Identical {order_type} order for asset {asset.symbol} was executed within "
                            f"the last {eff_policy.duplicate_order_window_seconds} seconds."
                        ),
                        threshold=eff_policy.duplicate_order_window_seconds,
                    )
                )

        # ----------------------------------------------------------------------
        # 2. Trade Velocity / Frequency Limit Check
        # ----------------------------------------------------------------------
        trade_count_60s = await self.risk_repo.get_trade_count_in_window(
            wallet_id=wallet.id,
            window_seconds=60,
            session=session,
        )
        metadata["trade_count_60s"] = trade_count_60s
        if trade_count_60s >= eff_policy.max_trades_per_minute:
            violations.append(
                RiskViolationDetail(
                    rule_name="TradeVelocity",
                    reason_code=RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value,
                    message=(
                        f"Trading frequency limit reached: {trade_count_60s} trades executed in the last "
                        f"60 seconds (limit: {eff_policy.max_trades_per_minute})."
                    ),
                    threshold=eff_policy.max_trades_per_minute,
                    actual_value=trade_count_60s,
                )
            )

        # ----------------------------------------------------------------------
        # 3. Daily Loss Limit Check (BUY only; SELL is exempt to allow de-risking)
        # ----------------------------------------------------------------------
        if normalized_order_type == "BUY":
            daily_net_loss = await self.risk_repo.get_daily_net_realized_loss(
                wallet_id=wallet.id,
                start_of_day_utc=start_of_today_utc,
                session=session,
            )
            metadata["daily_net_loss"] = str(daily_net_loss)
            with localcontext() as context:
                context.prec = 60
                daily_loss_warn_threshold = eff_policy.daily_loss_limit * Decimal("0.80")

            if daily_net_loss >= eff_policy.daily_loss_limit:
                violations.append(
                    RiskViolationDetail(
                        rule_name="DailyLossLimit",
                        reason_code=RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value,
                        message=(
                            f"Daily net realized loss limit reached ({daily_net_loss} >= "
                            f"{eff_policy.daily_loss_limit}). New BUY orders are blocked for today."
                        ),
                        threshold=eff_policy.daily_loss_limit,
                        actual_value=daily_net_loss,
                    )
                )
            elif daily_net_loss >= daily_loss_warn_threshold:
                warnings.append(
                    RiskViolationDetail(
                        rule_name="DailyLossLimit",
                        reason_code=RiskReasonCode.DAILY_LOSS_LIMIT_APPROACHING.value,
                        message="Daily net realized loss is approaching the configured maximum limit.",
                        threshold=eff_policy.daily_loss_limit,
                        actual_value=daily_net_loss,
                    )
                )

        # ----------------------------------------------------------------------
        # 4. Consecutive Loss Cooldown Check (BUY only; completed lifecycles)
        # ----------------------------------------------------------------------
        if normalized_order_type == "BUY":
            consecutive_losses, latest_close = await self.risk_repo.get_consecutive_losing_lifecycles(
                wallet_id=wallet.id,
                session=session,
            )
            metadata["consecutive_losing_lifecycles"] = consecutive_losses
            if (
                consecutive_losses >= eff_policy.consecutive_loss_threshold
                and latest_close is not None
            ):
                if latest_close.tzinfo is None:
                    latest_close = latest_close.replace(tzinfo=timezone.utc)
                else:
                    latest_close = latest_close.astimezone(timezone.utc)
                elapsed_seconds = (now_utc - latest_close).total_seconds()
                metadata["cooldown_elapsed_seconds"] = elapsed_seconds

                if elapsed_seconds < eff_policy.cooldown_period_seconds:
                    remaining_seconds = int(eff_policy.cooldown_period_seconds - elapsed_seconds)
                    metadata["remaining_cooldown_seconds"] = remaining_seconds
                    violations.append(
                        RiskViolationDetail(
                            rule_name="ConsecutiveLossCooldown",
                            reason_code=RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE.value,
                            message=(
                                f"Consecutive loss cooldown is active after {consecutive_losses} losing "
                                f"lifecycles. {remaining_seconds}s remaining in cooldown."
                            ),
                            threshold=eff_policy.cooldown_period_seconds,
                            actual_value=Decimal(str(round(elapsed_seconds, 1))),
                        )
                    )

        # ----------------------------------------------------------------------
        # 5. Maximum Asset Exposure Check (BUY only; consistent valuation)
        # ----------------------------------------------------------------------
        if normalized_order_type == "BUY":
            if not isinstance(wallet.balance, Decimal) or not wallet.balance.is_finite() or wallet.balance < ZERO:
                raise InvalidTradeAmountError("Wallet balance must be a finite non-negative Decimal value.")

            all_holdings = await self.trading_repo.get_all_net_holdings(wallet.id, session)
            target_current_qty = all_holdings.get(asset.id, ZERO)

            with localcontext() as context:
                context.prec = 60
                post_target_qty = target_current_qty + quantity
                post_target_val = post_target_qty * execution_price
                post_cash = wallet.balance - execution_notional

                # Sum other assets valuation using reference prices or historical weighted-average cost basis
                other_assets_val = ZERO
                avg_cost_map: dict[UUID, Decimal] | None = None
                for other_asset_id, other_qty in all_holdings.items():
                    if other_asset_id == asset.id or other_qty <= ZERO:
                        continue
                    other_asset = await self.trading_repo.get_asset_by_id(other_asset_id, session)
                    other_price = (
                        DEFAULT_REFERENCE_PRICES.get(other_asset.symbol.upper())
                        if other_asset is not None
                        else None
                    )
                    if other_price is not None:
                        other_assets_val += other_qty * other_price
                    else:
                        if avg_cost_map is None:
                            cost_lookup = getattr(self.risk_repo, "get_asset_average_cost_basis", None)
                            if callable(cost_lookup):
                                res = cost_lookup(wallet.id, session)
                                avg_cost_map = (await res) if hasattr(res, "__await__") else {}
                            else:
                                avg_cost_map = {}
                        avg_cost = avg_cost_map.get(other_asset_id, ZERO)
                        if avg_cost > ZERO:
                            other_assets_val += other_qty * avg_cost

                total_portfolio_post = post_cash + post_target_val + other_assets_val

                if total_portfolio_post > ZERO:
                    exposure_pct = (post_target_val / total_portfolio_post) * HUNDRED
                else:
                    exposure_pct = HUNDRED

                metadata["post_trade_exposure_pct"] = str(round(exposure_pct, 4))
                metadata["post_trade_total_portfolio"] = str(round(total_portfolio_post, 8))
                exposure_warn_threshold = eff_policy.max_asset_exposure_pct * Decimal("0.85")

                if exposure_pct > eff_policy.max_asset_exposure_pct:
                    violations.append(
                        RiskViolationDetail(
                            rule_name="MaxAssetExposure",
                            reason_code=RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value,
                            message=(
                                f"Post-trade exposure for {asset.symbol} ({exposure_pct:.2f}%) exceeds "
                                f"maximum permitted limit {eff_policy.max_asset_exposure_pct}%."
                            ),
                            threshold=eff_policy.max_asset_exposure_pct,
                            actual_value=exposure_pct,
                        )
                    )
                elif exposure_pct >= exposure_warn_threshold:
                    warnings.append(
                        RiskViolationDetail(
                            rule_name="MaxAssetExposure",
                            reason_code=RiskReasonCode.ASSET_EXPOSURE_APPROACHING_LIMIT.value,
                            message=f"Post-trade exposure for {asset.symbol} is approaching policy limit.",
                            threshold=eff_policy.max_asset_exposure_pct,
                            actual_value=exposure_pct,
                        )
                    )

        decision = RiskDecision.BLOCK if violations else (RiskDecision.WARN if warnings else RiskDecision.ALLOW)
        return RiskEvaluationResult(
            decision=decision,
            is_allowed=decision != RiskDecision.BLOCK,
            violations=violations,
            warnings=warnings,
            execution_price=execution_price,
            execution_notional=execution_notional,
            metadata=metadata,
        )

    async def persist_blocked_audit(
        self,
        user_id: UUID,
        wallet_id: UUID,
        asset_id: UUID,
        order_type: str,
        quantity: Decimal,
        submitted_price: Decimal,
        execution_price: Decimal,
        total_notional: Decimal,
        result: RiskEvaluationResult,
    ) -> RiskAuditLog:
        """Persist a BLOCK audit record in an independent session (survives rollback)."""
        audit_record = RiskAuditLog(
            user_id=user_id,
            wallet_id=wallet_id,
            asset_id=asset_id,
            order_type=order_type,
            requested_quantity=quantity,
            requested_price=submitted_price,
            execution_price=execution_price,
            total_notional=total_notional,
            decision=RiskDecision.BLOCK.value,
            violated_rules=[v.reason_code for v in result.violations],
            risk_metadata=result.metadata,
        )
        async with self.audit_session_factory() as audit_session:
            async with audit_session.begin():
                audit_session.add(audit_record)
        return audit_record

    def create_allowed_audit_record(
        self,
        user_id: UUID,
        wallet_id: UUID,
        asset_id: UUID,
        order_type: str,
        quantity: Decimal,
        submitted_price: Decimal,
        execution_price: Decimal,
        total_notional: Decimal,
        result: RiskEvaluationResult,
    ) -> RiskAuditLog:
        """Construct an ALLOW / WARN audit record to be staged in the active trade session."""
        return RiskAuditLog(
            user_id=user_id,
            wallet_id=wallet_id,
            asset_id=asset_id,
            order_type=order_type,
            requested_quantity=quantity,
            requested_price=submitted_price,
            execution_price=execution_price,
            total_notional=total_notional,
            decision=result.decision.value,
            violated_rules=[w.reason_code for w in result.warnings],
            risk_metadata=result.metadata,
        )

    def to_exception(self, result: RiskEvaluationResult) -> RiskBlockedError:
        """Convert a BLOCK evaluation result into the appropriate domain exception."""
        if not result.violations:
            return RiskBlockedError()

        first_violation = result.violations[0]
        code = first_violation.reason_code
        msg = first_violation.message
        violation_codes = [v.reason_code for v in result.violations]

        if code == RiskReasonCode.ORDER_NOTIONAL_EXCEEDED.value:
            return OrderNotionalExceededError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.ASSET_EXPOSURE_EXCEEDED.value:
            return AssetExposureExceededError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.DAILY_LOSS_LIMIT_EXCEEDED.value:
            return DailyLossLimitExceededError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value:
            return TradingFrequencyExceededError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.CONSECUTIVE_LOSS_COOLDOWN_ACTIVE.value:
            return ConsecutiveLossCooldownActiveError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.DUPLICATE_ORDER_DETECTED.value:
            return DuplicateOrderError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.STALE_MARKET_PRICE.value:
            return StalePriceError(message=msg, violations=violation_codes, risk_metadata=result.metadata)
        if code == RiskReasonCode.PRICE_DEVIATION_EXCEEDED.value:
            return PriceDeviationExceededError(message=msg, violations=violation_codes, risk_metadata=result.metadata)

        return RiskBlockedError(message=msg, error_code=code, violations=violation_codes, risk_metadata=result.metadata)
