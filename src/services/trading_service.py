from datetime import datetime, timezone
from decimal import Decimal, localcontext
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exceptions import (
    AssetInactiveError,
    AssetNotFoundError,
    CurrencyMismatchError,
    InsufficientFundsError,
    InsufficientHoldingsError,
    InvalidTradeAmountError,
    RiskBlockedError,
    TransactionNotFoundError,
    WalletNotFoundError,
)
from src.models import Asset, Transaction, Wallet
from src.repositories.risk_repository import RiskRepository
from src.repositories.trading_repository import TradingRepository
from src.repositories.wallet_repository import WalletRepository
from src.services.ledger_integrity_service import (
    GENESIS_HASH,
    LedgerIntegrityService,
)
from src.schemas import TradeHistoryItemResponse, TradeHistoryResponse, TradeType
from src.schemas.risk import RiskDecision, RiskEvaluationResult
from src.services.pricing_service import PricingService
from src.services.risk_guardian_service import RiskGuardianService


class _RiskStage2BlockedSignal(Exception):
    """Internal signal used to exit the atomic transaction block and trigger rollback."""

    def __init__(
        self,
        blocked_result: RiskEvaluationResult,
        wallet_id: UUID,
        asset_id: UUID,
        execution_price: Decimal,
        execution_notional: Decimal,
    ) -> None:
        self.blocked_result = blocked_result
        self.wallet_id = wallet_id
        self.asset_id = asset_id
        self.execution_price = execution_price
        self.execution_notional = execution_notional


class TradingService:
    """Execute atomic simulated BUY and SELL operations with Risk Guardian enforcement."""

    WALLET_MAX_INTEGER_DIGITS = 12
    TRANSACTION_MAX_INTEGER_DIGITS = 20
    MAX_DECIMAL_PLACES = 8

    def __init__(
        self,
        wallet_repo: WalletRepository | None = None,
        trading_repo: TradingRepository | None = None,
        risk_repo: RiskRepository | None = None,
        risk_service: RiskGuardianService | None = None,
        pricing_service: PricingService | None = None,
    ) -> None:
        self.wallet_repo = (
            wallet_repo if wallet_repo is not None else WalletRepository()
        )
        self.trading_repo = (
            trading_repo if trading_repo is not None else TradingRepository()
        )
        self.risk_repo = (
            risk_repo if risk_repo is not None else RiskRepository()
        )
        self.risk_service = risk_service
        self.pricing_service = (
            pricing_service
            if pricing_service is not None
            else (
                risk_service.pricing_service
                if risk_service is not None
                else PricingService()
            )
        )

    async def _get_non_locking_wallet(
        self,
        user_id: UUID,
        session: AsyncSession,
    ) -> Wallet | None:
        """Resolve user wallet without holding a row lock."""
        lookup = getattr(self.wallet_repo, "get_wallet_by_user_id", None)
        if callable(lookup):
            res = lookup(user_id, session)
            if hasattr(res, "__await__"):
                return await res
        return await self.wallet_repo.get_wallet_for_user_update(user_id, session)


    async def _create_ledger_transaction(
        self,
        transaction: Transaction,
        session: AsyncSession,
    ) -> Transaction:
        """Persist a transaction with its cryptographic chain hashes."""
        if transaction.id is None:
            transaction.id = uuid4()

        previous_hash = (
            await self.trading_repo.get_latest_transaction_hash(
                transaction.wallet_id,
                session,
            )
            or GENESIS_HASH
        )

        transaction.created_at = datetime.now(timezone.utc)

        # Normalize numeric values to the database's fixed 8-decimal scale.
        quantum = Decimal("0.00000001")

        for field_name in ("quantity", "price", "total_amount"):
            value = getattr(transaction, field_name)
            normalized_value = value.quantize(quantum)

            if normalized_value != value:
                raise InvalidTradeAmountError(
                    f"{field_name} must have at most 8 decimal places."
                )

            setattr(transaction, field_name, normalized_value)

        LedgerIntegrityService.prepare_transaction(
            transaction,
            previous_hash,
        )

        await self.trading_repo.create_transaction(transaction, session)
        await session.flush()

        return transaction

    @classmethod
    def _validate_amount(
        cls,
        value: Decimal,
        max_integer_digits: int,
        field_name: str,
    ) -> None:
        """Reject non-finite, over-precision and oversized Decimal values."""

        if not isinstance(value, Decimal) or not value.is_finite():
            raise InvalidTradeAmountError(
                f"{field_name} must be a finite Decimal value."
            )

        if value.is_zero():
            integer_digits = 0
            decimal_places = 0
        else:
            _, digits, exponent = value.as_tuple()

            trailing_zeros = 0
            for digit in reversed(digits):
                if digit != 0:
                    break
                trailing_zeros += 1

            effective_exponent = exponent + trailing_zeros
            decimal_places = max(-effective_exponent, 0)
            integer_digits = max(value.adjusted() + 1, 0)

        if decimal_places > cls.MAX_DECIMAL_PLACES:
            raise InvalidTradeAmountError(
                f"{field_name} cannot exceed "
                f"{cls.MAX_DECIMAL_PLACES} decimal places."
            )

        if integer_digits > max_integer_digits:
            raise InvalidTradeAmountError(
                f"{field_name} exceeds the supported integer digit limit."
            )

    @classmethod
    def _calculate_total(
        cls,
        quantity: Decimal,
        price: Decimal,
    ) -> Decimal:
        """Calculate a positive transaction total without silent rounding."""

        with localcontext() as context:
            context.prec = 60
            total = quantity * price

        cls._validate_amount(
            total,
            cls.TRANSACTION_MAX_INTEGER_DIGITS,
            "Transaction total",
        )

        if total <= 0:
            raise InvalidTradeAmountError(
                "Transaction total must be greater than zero."
            )

        return total

    async def _get_locked_wallet(
        self,
        user_id: UUID,
        session: AsyncSession,
    ):
        """Acquire the wallet row lock before reading trading state."""

        wallet = await self.wallet_repo.get_wallet_for_user_update(
            user_id,
            session,
        )

        if wallet is None:
            raise WalletNotFoundError(user_id)

        return wallet

    async def _get_tradable_asset(
        self,
        asset_id: UUID,
        wallet,
        session: AsyncSession,
    ):
        """Validate asset existence, activity and currency compatibility."""

        asset = await self.trading_repo.get_asset_by_id(
            asset_id,
            session,
        )

        if asset is None:
            raise AssetNotFoundError(asset_id)

        if not asset.is_active:
            raise AssetInactiveError(asset.symbol)

        if asset.currency != wallet.currency:
            raise CurrencyMismatchError(
                wallet.currency,
                asset.currency,
            )

        return asset

    async def validate_buy_preconditions(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
    ) -> tuple[Wallet, Asset, Decimal]:
        """Validate all business preconditions for a simulated BUY order.

        Verifies:
        1. Input amounts: Quantity and price are positive, finite Decimals within precision limits.
        2. Total cost: Calculated via exact Decimal arithmetic (quantity * price).
        3. Wallet validation: Resolves the authenticated user's wallet (raising WalletNotFoundError if missing).
        4. Asset validation: Resolves the target asset, verifying it exists, is active (raising AssetNotFoundError
           or AssetInactiveError), and matches the wallet's currency (raising CurrencyMismatchError).
        5. Balance validation: Verifies wallet.balance >= total_cost (raising InsufficientFundsError if balance < total_cost).

        Returns:
            tuple[Wallet, Asset, Decimal]: The locked wallet, tradable asset, and total cost.
        """
        self._validate_amount(quantity, 16, "Quantity")
        self._validate_amount(price, 16, "Price")

        if quantity <= 0 or price <= 0:
            raise InvalidTradeAmountError(
                "Quantity and price must be greater than zero."
            )

        total_cost = self._calculate_total(quantity, price)

        wallet = await self._get_locked_wallet(user_id, session)
        asset = await self._get_tradable_asset(asset_id, wallet, session)

        self._validate_amount(
            wallet.balance,
            self.WALLET_MAX_INTEGER_DIGITS,
            "Wallet balance",
        )

        if wallet.balance < total_cost:
            raise InsufficientFundsError(
                available=wallet.balance,
                required=total_cost,
            )

        return wallet, asset, total_cost

    async def execute_buy(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Execute atomic simulated BUY order with optional Risk Guardian enforcement."""
        if self.risk_service is None:
            return await self._execute_buy_baseline(
                user_id=user_id,
                asset_id=asset_id,
                quantity=quantity,
                price=price,
                session=session,
                idempotency_key=idempotency_key,
            )
        return await self._execute_buy_with_risk_guardian(
            user_id=user_id,
            asset_id=asset_id,
            quantity=quantity,
            price=price,
            session=session,
            idempotency_key=idempotency_key,
        )

    async def _execute_buy_baseline(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Deduct wallet funds and insert a BUY ledger record atomically without Risk Guardian."""
        async with session.begin():
            wallet, asset, total_cost = await self.validate_buy_preconditions(
                user_id=user_id,
                asset_id=asset_id,
                quantity=quantity,
                price=price,
                session=session,
            )

            with localcontext() as context:
                context.prec = 60
                new_balance = wallet.balance - total_cost

            self._validate_amount(
                new_balance,
                self.WALLET_MAX_INTEGER_DIGITS,
                "Updated wallet balance",
            )

            await self.wallet_repo.update_balance(wallet, new_balance)

            transaction = Transaction(
                wallet_id=wallet.id,
                asset_id=asset.id,
                transaction_type="BUY",
                quantity=quantity,
                price=price,
                total_amount=total_cost,
                idempotency_key=idempotency_key,
            )

            await self._create_ledger_transaction(
                transaction,
                session,
            )

        return transaction

    async def _execute_buy_with_risk_guardian(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Execute atomic simulated BUY order with Risk Guardian enforcement."""
        # ----------------------------------------------------------------------
        # PHASE 1: Pre-Transaction Validation & Non-Locking Reads
        # ----------------------------------------------------------------------
        self._validate_amount(quantity, 16, "Quantity")
        self._validate_amount(price, 16, "Price")

        if quantity <= 0 or price <= 0:
            raise InvalidTradeAmountError(
                "Quantity and price must be greater than zero."
            )

        submitted_notional = self._calculate_total(quantity, price)

        wallet = await self._get_non_locking_wallet(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)
        wallet_id = wallet.id
        wallet_currency = wallet.currency

        asset = await self.trading_repo.get_asset_by_id(asset_id, session)
        if asset is None:
            raise AssetNotFoundError(asset_id)

        if not asset.is_active:
            raise AssetInactiveError(asset.symbol)

        if asset.currency != wallet_currency:
            raise CurrencyMismatchError(wallet_currency, asset.currency)
        asset_symbol = asset.symbol

        policy = await self.risk_repo.get_policy_for_user(user_id, session)
        policy_snapshot = self.risk_service.snapshot_policy(policy)

        in_tx_fn = getattr(session, "in_transaction", None)
        if callable(in_tx_fn):
            in_tx = in_tx_fn()
            if in_tx is True and hasattr(session, "rollback"):
                rb = session.rollback()
                if hasattr(rb, "__await__"):
                    await rb

        market_quote = await self.pricing_service.get_price(asset_symbol)

        stage1_result = self.risk_service.evaluate_stage1(
            user_id=user_id,
            wallet_id=wallet_id,
            asset=None,
            asset_id=asset_id,
            asset_symbol=asset_symbol,
            quantity=quantity,
            submitted_price=price,
            submitted_notional=submitted_notional,
            quote=market_quote,
            policy=policy_snapshot,
            order_type="BUY",
        )

        if stage1_result.decision == RiskDecision.BLOCK:
            await self.risk_service.persist_blocked_audit(
                user_id=user_id,
                wallet_id=wallet_id,
                asset_id=asset_id,
                order_type="BUY",
                quantity=quantity,
                submitted_price=price,
                execution_price=price,
                total_notional=submitted_notional,
                result=stage1_result,
            )
            raise self.risk_service.to_exception(stage1_result)

        # ----------------------------------------------------------------------
        # PHASE 2 & 3: Atomic Transaction Scope
        # ----------------------------------------------------------------------
        try:
            async with session.begin():
                locked_wallet = await self._get_locked_wallet(user_id, session)
                locked_asset = await self._get_tradable_asset(
                    asset_id, locked_wallet, session
                )

                execution_price, price_warnings = self.risk_service.resolve_execution_price(
                    order_type="BUY",
                    submitted_price=price,
                    market_price=market_quote.price,
                )
                self._validate_amount(execution_price, 16, "Execution price")
                execution_notional = self._calculate_total(quantity, execution_price)

                stage2_result = await self.risk_service.evaluate_stage2(
                    user_id=user_id,
                    wallet=locked_wallet,
                    asset=locked_asset,
                    order_type="BUY",
                    quantity=quantity,
                    execution_price=execution_price,
                    execution_notional=execution_notional,
                    submitted_price=price,
                    submitted_notional=submitted_notional,
                    market_quote=market_quote,
                    policy=policy_snapshot,
                    session=session,
                    idempotency_key=idempotency_key,
                )
                stage2_result.warnings.extend(price_warnings)
                stage2_result.metadata["price_adjusted"] = len(price_warnings) > 0
                if stage2_result.decision != RiskDecision.BLOCK and stage2_result.warnings:
                    stage2_result.decision = RiskDecision.WARN

                if stage2_result.decision == RiskDecision.BLOCK:
                    raise _RiskStage2BlockedSignal(
                        blocked_result=stage2_result,
                        wallet_id=locked_wallet.id,
                        asset_id=locked_asset.id,
                        execution_price=execution_price,
                        execution_notional=execution_notional,
                    )

                self._validate_amount(
                    locked_wallet.balance,
                    self.WALLET_MAX_INTEGER_DIGITS,
                    "Wallet balance",
                )

                if locked_wallet.balance < execution_notional:
                    raise InsufficientFundsError(
                        available=locked_wallet.balance,
                        required=execution_notional,
                    )

                with localcontext() as context:
                    context.prec = 60
                    new_balance = locked_wallet.balance - execution_notional

                self._validate_amount(
                    new_balance,
                    self.WALLET_MAX_INTEGER_DIGITS,
                    "Updated wallet balance",
                )

                await self.wallet_repo.update_balance(locked_wallet, new_balance)

                transaction = Transaction(
                    wallet_id=locked_wallet.id,
                    asset_id=locked_asset.id,
                    transaction_type="BUY",
                    quantity=quantity,
                    price=execution_price,
                    total_amount=execution_notional,
                    idempotency_key=idempotency_key,
                )

                await self._create_ledger_transaction(
                    transaction,
                    session,
                )

                audit_log = self.risk_service.create_allowed_audit_record(
                    user_id=user_id,
                    wallet_id=locked_wallet.id,
                    asset_id=locked_asset.id,
                    order_type="BUY",
                    quantity=quantity,
                    submitted_price=price,
                    execution_price=execution_price,
                    total_notional=execution_notional,
                    result=stage2_result,
                )
                await self.risk_repo.save_audit_log(audit_log, session)

                await session.flush()

        except _RiskStage2BlockedSignal as sig:
            await self.risk_service.persist_blocked_audit(
                user_id=user_id,
                wallet_id=sig.wallet_id,
                asset_id=sig.asset_id,
                order_type="BUY",
                quantity=quantity,
                submitted_price=price,
                execution_price=sig.execution_price,
                total_notional=sig.execution_notional,
                result=sig.blocked_result,
            )
            raise self.risk_service.to_exception(sig.blocked_result)

        return transaction

    async def validate_sell_preconditions(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
    ) -> tuple[Wallet, Asset, Decimal]:
        """Validate all business preconditions for a simulated SELL order.

        Verifies:
        1. Input amounts: Quantity and price are positive, finite Decimals within precision limits.
        2. Total proceeds: Calculated via exact Decimal arithmetic (quantity * price).
        3. Wallet validation: Resolves the authenticated user's wallet (raising WalletNotFoundError if missing).
        4. Asset validation: Resolves the target asset, verifying it exists, is active (raising AssetNotFoundError
           or AssetInactiveError), and matches the wallet's currency (raising CurrencyMismatchError).
        5. Balance validation: Validates the current wallet balance format.
        6. Holdings validation: Verifies user net holdings >= quantity (raising InsufficientHoldingsError if net holdings < quantity).

        Returns:
            tuple[Wallet, Asset, Decimal]: The locked wallet, tradable asset, and total proceeds.
        """
        self._validate_amount(quantity, 16, "Quantity")
        self._validate_amount(price, 16, "Price")

        if quantity <= 0 or price <= 0:
            raise InvalidTradeAmountError(
                "Quantity and price must be greater than zero."
            )

        total_proceeds = self._calculate_total(quantity, price)

        wallet = await self._get_locked_wallet(user_id, session)
        asset = await self._get_tradable_asset(asset_id, wallet, session)

        self._validate_amount(
            wallet.balance,
            self.WALLET_MAX_INTEGER_DIGITS,
            "Wallet balance",
        )

        available_holdings = await self.trading_repo.get_net_holdings(
            wallet.id,
            asset.id,
            session,
        )

        if available_holdings < quantity:
            raise InsufficientHoldingsError(
                available=available_holdings,
                requested=quantity,
            )

        return wallet, asset, total_proceeds

    async def execute_sell(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Execute atomic simulated SELL order with optional Risk Guardian enforcement."""
        if self.risk_service is None:
            return await self._execute_sell_baseline(
                user_id=user_id,
                asset_id=asset_id,
                quantity=quantity,
                price=price,
                session=session,
                idempotency_key=idempotency_key,
            )
        return await self._execute_sell_with_risk_guardian(
            user_id=user_id,
            asset_id=asset_id,
            quantity=quantity,
            price=price,
            session=session,
            idempotency_key=idempotency_key,
        )

    async def _execute_sell_baseline(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Credit wallet funds and insert a SELL ledger record atomically without Risk Guardian."""
        async with session.begin():
            wallet, asset, total_proceeds = await self.validate_sell_preconditions(
                user_id=user_id,
                asset_id=asset_id,
                quantity=quantity,
                price=price,
                session=session,
            )

            with localcontext() as context:
                context.prec = 60
                new_balance = wallet.balance + total_proceeds

            self._validate_amount(
                new_balance,
                self.WALLET_MAX_INTEGER_DIGITS,
                "Updated wallet balance",
            )

            await self.wallet_repo.update_balance(wallet, new_balance)

            transaction = Transaction(
                wallet_id=wallet.id,
                asset_id=asset.id,
                transaction_type="SELL",
                quantity=quantity,
                price=price,
                total_amount=total_proceeds,
                idempotency_key=idempotency_key,
            )

            await self._create_ledger_transaction(
                transaction,
                session,
            )

        return transaction

    async def _execute_sell_with_risk_guardian(
        self,
        user_id: UUID,
        asset_id: UUID,
        quantity: Decimal,
        price: Decimal,
        session: AsyncSession,
        idempotency_key: str | None = None,
    ) -> Transaction:
        """Credit wallet funds and insert a SELL ledger record atomically with Risk Guardian enforcement."""
        # ----------------------------------------------------------------------
        # PHASE 1: Pre-Transaction Validation & Non-Locking Reads
        # ----------------------------------------------------------------------
        self._validate_amount(quantity, 16, "Quantity")
        self._validate_amount(price, 16, "Price")

        if quantity <= 0 or price <= 0:
            raise InvalidTradeAmountError(
                "Quantity and price must be greater than zero."
            )

        submitted_notional = self._calculate_total(quantity, price)

        wallet = await self._get_non_locking_wallet(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)
        wallet_id = wallet.id
        wallet_currency = wallet.currency

        asset = await self.trading_repo.get_asset_by_id(asset_id, session)
        if asset is None:
            raise AssetNotFoundError(asset_id)

        if not asset.is_active:
            raise AssetInactiveError(asset.symbol)

        if asset.currency != wallet_currency:
            raise CurrencyMismatchError(wallet_currency, asset.currency)
        asset_symbol = asset.symbol

        policy = await self.risk_repo.get_policy_for_user(user_id, session)
        policy_snapshot = self.risk_service.snapshot_policy(policy)

        in_tx_fn = getattr(session, "in_transaction", None)
        if callable(in_tx_fn):
            in_tx = in_tx_fn()
            if in_tx is True and hasattr(session, "rollback"):
                rb = session.rollback()
                if hasattr(rb, "__await__"):
                    await rb

        market_quote = await self.pricing_service.get_price(asset_symbol)

        stage1_result = self.risk_service.evaluate_stage1(
            user_id=user_id,
            wallet_id=wallet_id,
            asset=None,
            asset_id=asset_id,
            asset_symbol=asset_symbol,
            quantity=quantity,
            submitted_price=price,
            submitted_notional=submitted_notional,
            quote=market_quote,
            policy=policy_snapshot,
            order_type="SELL",
        )

        if stage1_result.decision == RiskDecision.BLOCK:
            await self.risk_service.persist_blocked_audit(
                user_id=user_id,
                wallet_id=wallet_id,
                asset_id=asset_id,
                order_type="SELL",
                quantity=quantity,
                submitted_price=price,
                execution_price=price,
                total_notional=submitted_notional,
                result=stage1_result,
            )
            raise self.risk_service.to_exception(stage1_result)

        # ----------------------------------------------------------------------
        # PHASE 2 & 3: Atomic Transaction Scope
        # ----------------------------------------------------------------------
        try:
            async with session.begin():
                locked_wallet = await self._get_locked_wallet(user_id, session)
                locked_asset = await self._get_tradable_asset(
                    asset_id, locked_wallet, session
                )

                execution_price, price_warnings = self.risk_service.resolve_execution_price(
                    order_type="SELL",
                    submitted_price=price,
                    market_price=market_quote.price,
                )
                self._validate_amount(execution_price, 16, "Execution price")
                execution_notional = self._calculate_total(quantity, execution_price)

                stage2_result = await self.risk_service.evaluate_stage2(
                    user_id=user_id,
                    wallet=locked_wallet,
                    asset=locked_asset,
                    order_type="SELL",
                    quantity=quantity,
                    execution_price=execution_price,
                    execution_notional=execution_notional,
                    submitted_price=price,
                    submitted_notional=submitted_notional,
                    market_quote=market_quote,
                    policy=policy_snapshot,
                    session=session,
                    idempotency_key=idempotency_key,
                )
                stage2_result.warnings.extend(price_warnings)
                stage2_result.metadata["price_adjusted"] = len(price_warnings) > 0
                if stage2_result.decision != RiskDecision.BLOCK and stage2_result.warnings:
                    stage2_result.decision = RiskDecision.WARN

                if stage2_result.decision == RiskDecision.BLOCK:
                    raise _RiskStage2BlockedSignal(
                        blocked_result=stage2_result,
                        wallet_id=locked_wallet.id,
                        asset_id=locked_asset.id,
                        execution_price=execution_price,
                        execution_notional=execution_notional,
                    )

                self._validate_amount(
                    locked_wallet.balance,
                    self.WALLET_MAX_INTEGER_DIGITS,
                    "Wallet balance",
                )

                available_holdings = await self.trading_repo.get_net_holdings(
                    locked_wallet.id,
                    locked_asset.id,
                    session,
                )

                if available_holdings < quantity:
                    raise InsufficientHoldingsError(
                        available=available_holdings,
                        requested=quantity,
                    )

                with localcontext() as context:
                    context.prec = 60
                    new_balance = locked_wallet.balance + execution_notional

                self._validate_amount(
                    new_balance,
                    self.WALLET_MAX_INTEGER_DIGITS,
                    "Updated wallet balance",
                )

                await self.wallet_repo.update_balance(locked_wallet, new_balance)

                transaction = Transaction(
                    wallet_id=locked_wallet.id,
                    asset_id=locked_asset.id,
                    transaction_type="SELL",
                    quantity=quantity,
                    price=execution_price,
                    total_amount=execution_notional,
                    idempotency_key=idempotency_key,
                )

                await self._create_ledger_transaction(
                    transaction,
                    session,
                )

                audit_log = self.risk_service.create_allowed_audit_record(
                    user_id=user_id,
                    wallet_id=locked_wallet.id,
                    asset_id=locked_asset.id,
                    order_type="SELL",
                    quantity=quantity,
                    submitted_price=price,
                    execution_price=execution_price,
                    total_notional=execution_notional,
                    result=stage2_result,
                )
                await self.risk_repo.save_audit_log(audit_log, session)

                await session.flush()

        except _RiskStage2BlockedSignal as sig:
            await self.risk_service.persist_blocked_audit(
                user_id=user_id,
                wallet_id=sig.wallet_id,
                asset_id=sig.asset_id,
                order_type="SELL",
                quantity=quantity,
                submitted_price=price,
                execution_price=sig.execution_price,
                total_notional=sig.execution_notional,
                result=sig.blocked_result,
            )
            raise self.risk_service.to_exception(sig.blocked_result)

        return transaction

    async def get_transaction_history(
        self,
        user_id: UUID,
        session: AsyncSession,
        *,
        asset_id: UUID | None = None,
        transaction_type: str | None = None,
        start_at: datetime | None = None,
        end_at: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> TradeHistoryResponse:
        """Retrieve paginated trade transaction history for an authenticated user."""
        wallet = await self.wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        if start_at is not None and end_at is not None and start_at > end_at:
            raise InvalidTradeAmountError("start_at cannot be after end_at.")

        rows = await self.trading_repo.get_transaction_history(
            wallet_id=wallet.id,
            session=session,
            asset_id=asset_id,
            transaction_type=transaction_type,
            start_at=start_at,
            end_at=end_at,
            limit=limit,
            offset=offset,
        )

        total = await self.trading_repo.count_transaction_history(
            wallet_id=wallet.id,
            session=session,
            asset_id=asset_id,
            transaction_type=transaction_type,
            start_at=start_at,
            end_at=end_at,
        )

        items = [
            TradeHistoryItemResponse(
                id=tx.id,
                wallet_id=tx.wallet_id,
                asset_id=tx.asset_id,
                symbol=asset.symbol,
                asset_name=asset.name,
                transaction_type=TradeType(tx.transaction_type),
                quantity=tx.quantity,
                price=tx.price,
                total_amount=tx.total_amount,
                currency=asset.currency,
                created_at=tx.created_at,
            )
            for tx, asset in rows
        ]

        return TradeHistoryResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=items,
        )

    async def get_transaction_by_id(
        self,
        transaction_id: UUID,
        user_id: UUID,
        session: AsyncSession,
    ) -> TradeHistoryItemResponse:
        """Retrieve details of a specific transaction for an authenticated user."""
        wallet = await self.wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        row = await self.trading_repo.get_transaction_by_id(
            transaction_id=transaction_id,
            wallet_id=wallet.id,
            session=session,
        )
        if row is None:
            raise TransactionNotFoundError(transaction_id)

        tx, asset = row
        return TradeHistoryItemResponse(
            id=tx.id,
            wallet_id=tx.wallet_id,
            asset_id=tx.asset_id,
            symbol=asset.symbol,
            asset_name=asset.name,
            transaction_type=TradeType(tx.transaction_type),
            quantity=tx.quantity,
            price=tx.price,
            total_amount=tx.total_amount,
            currency=asset.currency,
            created_at=tx.created_at,
        )

    async def get_user_holdings(
        self,
        user_id: UUID,
        session: AsyncSession,
    ) -> dict[UUID, Decimal]:
        """Retrieve active positive net holdings across all assets for an authenticated user."""
        wallet = await self.wallet_repo.get_wallet_by_user_id(user_id, session)
        if wallet is None:
            raise WalletNotFoundError(user_id)

        return await self.trading_repo.get_all_net_holdings(
            wallet_id=wallet.id,
            session=session,
        )
