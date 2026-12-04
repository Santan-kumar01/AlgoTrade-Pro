import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import delete, select

from src.core.exceptions import (
    AssetExposureExceededError,
    DuplicateOrderError,
    RiskBlockedError,
    TradingFrequencyExceededError,
)
from src.models import Asset, RiskAuditLog, RiskPolicy, Transaction, Wallet
from src.repositories.risk_repository import RiskRepository
from src.repositories.trading_repository import TradingRepository
from src.repositories.wallet_repository import WalletRepository
from src.schemas.pricing import PriceResponse
from src.schemas.risk import RiskDecision, RiskReasonCode
from src.services.pricing_service import PricingService
from src.services.risk_guardian_service import RiskGuardianService
from src.services.trading_service import TradingService


@pytest.fixture
async def custom_policy_factory(db_session_factory):
    """Factory fixture to create and clean up custom RiskPolicy records for testing."""
    created_policy_ids = []

    async def _create_policy(user_id=None, **kwargs):
        async with db_session_factory() as session:
            defaults = {
                "is_global": user_id is None,
                "user_id": user_id,
                "max_order_notional": Decimal("50000.00000000"),
                "max_asset_exposure_pct": Decimal("30.00"),
                "daily_loss_limit": Decimal("10000.00000000"),
                "max_trades_per_minute": 10,
                "consecutive_loss_threshold": 3,
                "cooldown_period_seconds": 300,
                "duplicate_order_window_seconds": 0,  # 0 disables window check unless needed
                "max_price_deviation_pct": Decimal("5.00"),
                "max_quote_age_seconds": 60,
                "is_active": True,
            }
            defaults.update(kwargs)
            policy = RiskPolicy(**defaults)
            session.add(policy)
            await session.commit()
            await session.refresh(policy)
            created_policy_ids.append(policy.id)
            return policy

    yield _create_policy

    async with db_session_factory() as cleanup_session:
        for pid in created_policy_ids:
            await cleanup_session.execute(
                delete(RiskPolicy).where(RiskPolicy.id == pid)
            )
        await cleanup_session.commit()


@pytest.mark.asyncio
async def test_stage2_blocked_audit_persists_after_rollback_without_deadlock(
    db_session_factory,
    trading_user,
    trading_asset,
    custom_policy_factory,
):
    """Verify that a Stage 2 block rolls back the trade transaction first,

    releases the wallet lock, and persists exactly one BLOCK audit record
    via an autonomous session without deadlock or transaction corruption.
    """
    user, wallet = trading_user
    # Limit max trades to 1 per minute for this user
    await custom_policy_factory(
        user_id=user.id,
        max_trades_per_minute=1,
    )

    fixed_quote = PriceResponse(
        symbol=trading_asset.symbol,
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_pricing = MagicMock(spec=PricingService)
    mock_pricing.get_price = AsyncMock(return_value=fixed_quote)

    risk_service = RiskGuardianService(
        pricing_service=mock_pricing,
        audit_session_factory=db_session_factory,
    )
    service = TradingService(risk_service=risk_service)

    # First trade: 1 unit @ $100 -> succeeds
    async with db_session_factory() as session:
        tx1 = await service.execute_buy(
            user_id=user.id,
            asset_id=trading_asset.id,
            quantity=Decimal("1.00000000"),
            price=Decimal("100.00000000"),
            session=session,
        )
        assert tx1 is not None

    # Second trade immediately: 1 unit @ $100 -> Stage 2 frequency limit exceeded -> BLOCK
    with pytest.raises(TradingFrequencyExceededError) as exc_info:
        async with db_session_factory() as session:
            await service.execute_buy(
                user_id=user.id,
                asset_id=trading_asset.id,
                quantity=Decimal("1.00000000"),
                price=Decimal("100.00000000"),
                session=session,
            )

    assert exc_info.value.error_code == RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value

    # Verify database state in an independent session
    async with db_session_factory() as verification_session:
        updated_wallet = await verification_session.get(Wallet, wallet.id)
        assert updated_wallet.balance == Decimal("9900.00000000")  # Only trade 1 deducted

        tx_query = await verification_session.execute(
            select(Transaction).where(Transaction.wallet_id == wallet.id)
        )
        transactions = tx_query.scalars().all()
        assert len(transactions) == 1

        audit_query = await verification_session.execute(
            select(RiskAuditLog)
            .where(RiskAuditLog.wallet_id == wallet.id)
            .order_by(RiskAuditLog.created_at.asc())
        )
        audits = audit_query.scalars().all()
        assert len(audits) == 2
        assert audits[0].decision == RiskDecision.ALLOW.value
        assert audits[1].decision == RiskDecision.BLOCK.value
        assert RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value in audits[1].violated_rules


@pytest.mark.asyncio
async def test_mid_flight_failure_leaves_no_traces(
    db_session_factory,
    trading_user,
    trading_asset,
    custom_policy_factory,
):
    """Verify an unexpected exception mid-flight inside the atomic trading block

    triggers a clean rollback, leaving balance untouched, no transactions,
    and no orphaned ALLOW audit records.
    """
    user, wallet = trading_user
    await custom_policy_factory(user_id=user.id)

    fixed_quote = PriceResponse(
        symbol=trading_asset.symbol,
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_pricing = MagicMock(spec=PricingService)
    mock_pricing.get_price = AsyncMock(return_value=fixed_quote)

    risk_service = RiskGuardianService(
        pricing_service=mock_pricing,
        audit_session_factory=db_session_factory,
    )
    service = TradingService(risk_service=risk_service)

    # Patch create_transaction to raise an unexpected runtime error
    with patch.object(
        service.trading_repo,
        "create_transaction",
        side_effect=RuntimeError("Simulated mid-flight crash"),
    ):
        with pytest.raises(RuntimeError, match="Simulated mid-flight crash"):
            async with db_session_factory() as session:
                await service.execute_buy(
                    user_id=user.id,
                    asset_id=trading_asset.id,
                    quantity=Decimal("1.00000000"),
                    price=Decimal("100.00000000"),
                    session=session,
                )

    # Verify no persistent changes
    async with db_session_factory() as verification_session:
        updated_wallet = await verification_session.get(Wallet, wallet.id)
        assert updated_wallet.balance == Decimal("10000.00000000")

        tx_query = await verification_session.execute(
            select(Transaction).where(Transaction.wallet_id == wallet.id)
        )
        assert tx_query.scalars().all() == []

        audit_query = await verification_session.execute(
            select(RiskAuditLog).where(RiskAuditLog.wallet_id == wallet.id)
        )
        assert audit_query.scalars().all() == []


@pytest.mark.asyncio
async def test_concurrent_orders_exposure_serialized_by_row_lock(
    db_session_factory,
    trading_user,
    trading_asset,
    custom_policy_factory,
):
    """Verify that concurrent orders against the same wallet are serialized by the row lock,

    and subsequent orders properly evaluate updated post-trade exposure.
    - Wallet cash: $10,000
    - Policy limit: 30% exposure
    - Order size: 2 units @ $1,000 = $2,000 notional (20% of $10,000 portfolio)
    - 3 concurrent orders:
      - Order 1: post-exposure 20% <= 30% -> ALLOWED
      - Order 2: post-exposure 40% > 30% -> BLOCKED
      - Order 3: post-exposure 40% > 30% -> BLOCKED
    """
    user, wallet = trading_user
    await custom_policy_factory(
        user_id=user.id,
        max_asset_exposure_pct=Decimal("30.00"),
        max_trades_per_minute=20,
    )

    fixed_quote = PriceResponse(
        symbol=trading_asset.symbol,
        price=Decimal("1000.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_pricing = MagicMock(spec=PricingService)
    mock_pricing.get_price = AsyncMock(return_value=fixed_quote)

    risk_service = RiskGuardianService(
        pricing_service=mock_pricing,
        audit_session_factory=db_session_factory,
    )
    service = TradingService(risk_service=risk_service)

    ready_event = asyncio.Event()
    counter_lock = asyncio.Lock()
    ready_count = 0
    total_tasks = 3

    async def synchronize():
        nonlocal ready_count
        async with counter_lock:
            ready_count += 1
            if ready_count == total_tasks:
                ready_event.set()
        await asyncio.wait_for(ready_event.wait(), timeout=5.0)

    async def run_order():
        async with db_session_factory() as session:
            await synchronize()
            return await service.execute_buy(
                user_id=user.id,
                asset_id=trading_asset.id,
                quantity=Decimal("2.00000000"),
                price=Decimal("1000.00000000"),
                session=session,
            )

    results = await asyncio.wait_for(
        asyncio.gather(*(run_order() for _ in range(total_tasks)), return_exceptions=True),
        timeout=15.0,
    )

    successful = [r for r in results if isinstance(r, Transaction)]
    blocked = [r for r in results if isinstance(r, AssetExposureExceededError)]

    assert len(successful) == 1
    assert len(blocked) == 2

    async with db_session_factory() as verification_session:
        updated_wallet = await verification_session.get(Wallet, wallet.id)
        assert updated_wallet.balance == Decimal("8000.00000000")

        tx_query = await verification_session.execute(
            select(Transaction).where(Transaction.wallet_id == wallet.id)
        )
        assert len(tx_query.scalars().all()) == 1

        audit_query = await verification_session.execute(
            select(RiskAuditLog)
            .where(RiskAuditLog.wallet_id == wallet.id)
            .order_by(RiskAuditLog.created_at.asc())
        )
        audits = audit_query.scalars().all()
        assert len(audits) == 3
        allow_audits = [a for a in audits if a.decision == RiskDecision.ALLOW.value]
        block_audits = [a for a in audits if a.decision == RiskDecision.BLOCK.value]
        assert len(allow_audits) == 1
        assert len(block_audits) == 2


@pytest.mark.asyncio
async def test_concurrent_orders_idempotency_key_collision(
    db_session_factory,
    trading_user,
    trading_asset,
    custom_policy_factory,
):
    """Verify that 2 concurrent orders with the identical idempotency key

    execute exactly once; the duplicate is blocked with DuplicateOrderError.
    """
    user, wallet = trading_user
    await custom_policy_factory(user_id=user.id)

    fixed_quote = PriceResponse(
        symbol=trading_asset.symbol,
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_pricing = MagicMock(spec=PricingService)
    mock_pricing.get_price = AsyncMock(return_value=fixed_quote)

    risk_service = RiskGuardianService(
        pricing_service=mock_pricing,
        audit_session_factory=db_session_factory,
    )
    service = TradingService(risk_service=risk_service)

    idempotency_key = "idemp-collision-test-key"
    ready_event = asyncio.Event()
    counter_lock = asyncio.Lock()
    ready_count = 0

    async def synchronize():
        nonlocal ready_count
        async with counter_lock:
            ready_count += 1
            if ready_count == 2:
                ready_event.set()
        await asyncio.wait_for(ready_event.wait(), timeout=5.0)

    async def run_order():
        async with db_session_factory() as session:
            await synchronize()
            return await service.execute_buy(
                user_id=user.id,
                asset_id=trading_asset.id,
                quantity=Decimal("1.00000000"),
                price=Decimal("100.00000000"),
                session=session,
                idempotency_key=idempotency_key,
            )

    results = await asyncio.wait_for(
        asyncio.gather(run_order(), run_order(), return_exceptions=True),
        timeout=10.0,
    )

    successful = [r for r in results if isinstance(r, Transaction)]
    blocked = [r for r in results if isinstance(r, DuplicateOrderError)]

    assert len(successful) == 1
    assert len(blocked) == 1

    async with db_session_factory() as verification_session:
        updated_wallet = await verification_session.get(Wallet, wallet.id)
        assert updated_wallet.balance == Decimal("9900.00000000")

        tx_query = await verification_session.execute(
            select(Transaction).where(
                Transaction.wallet_id == wallet.id,
                Transaction.idempotency_key == idempotency_key,
            )
        )
        assert len(tx_query.scalars().all()) == 1


@pytest.mark.asyncio
async def test_concurrent_orders_trade_velocity_limit(
    db_session_factory,
    trading_user,
    trading_asset,
    custom_policy_factory,
):
    """Verify that 10 concurrent orders for the same wallet against a 5-trades-per-minute limit

    result in exactly 5 successful trades and 5 blocked trades with TRADING_FREQUENCY_EXCEEDED.
    All operations are serialized by the wallet row lock.
    """
    user, wallet = trading_user
    # Configure policy: maximum 5 trades per rolling 60 seconds
    await custom_policy_factory(
        user_id=user.id,
        max_trades_per_minute=5,
        max_order_notional=Decimal("50000.00000000"),
        max_asset_exposure_pct=Decimal("100.00"),  # Avoid exposure interference
    )

    fixed_quote = PriceResponse(
        symbol=trading_asset.symbol,
        price=Decimal("100.00000000"),
        currency="USD",
        timestamp=datetime.now(timezone.utc),
        source="simulated",
    )
    mock_pricing = MagicMock(spec=PricingService)
    mock_pricing.get_price = AsyncMock(return_value=fixed_quote)

    risk_service = RiskGuardianService(
        pricing_service=mock_pricing,
        audit_session_factory=db_session_factory,
    )
    service = TradingService(risk_service=risk_service)

    total_tasks = 10
    ready_event = asyncio.Event()
    counter_lock = asyncio.Lock()
    ready_count = 0

    async def synchronize():
        nonlocal ready_count
        async with counter_lock:
            ready_count += 1
            if ready_count == total_tasks:
                ready_event.set()
        await asyncio.wait_for(ready_event.wait(), timeout=10.0)

    async def run_order():
        async with db_session_factory() as session:
            await synchronize()

            return await service.execute_buy(
                user_id=user.id,
                asset_id=trading_asset.id,
                quantity=Decimal("1.00000000"),
                price=Decimal("100.00000000"),
                session=session,
            )
    results = await asyncio.wait_for(
        asyncio.gather(*(run_order() for _ in range(total_tasks)), return_exceptions=True),
        timeout=25.0,
    )

    successful = [r for r in results if isinstance(r, Transaction)]
    blocked = [
        r for r in results
        if isinstance(r, TradingFrequencyExceededError)
        and r.error_code == RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value
    ]

    assert len(successful) == 5, f"Expected 5 successful trades, got {len(successful)} (results: {results})"
    assert len(blocked) == 5, f"Expected 5 blocked trades, got {len(blocked)}"

    async with db_session_factory() as verification_session:
        updated_wallet = await verification_session.get(Wallet, wallet.id)
        # 10,000 - (5 * 100) = 9,500
        assert updated_wallet.balance == Decimal("9500.00000000")

        tx_query = await verification_session.execute(
            select(Transaction).where(Transaction.wallet_id == wallet.id)
        )
        transactions = tx_query.scalars().all()
        assert len(transactions) == 5

        audit_query = await verification_session.execute(
            select(RiskAuditLog)
            .where(RiskAuditLog.wallet_id == wallet.id)
            .order_by(RiskAuditLog.created_at.asc())
        )
        audits = audit_query.scalars().all()
        assert len(audits) == 10

        allow_audits = [a for a in audits if a.decision == RiskDecision.ALLOW.value]
        block_audits = [a for a in audits if a.decision == RiskDecision.BLOCK.value]
        assert len(allow_audits) == 5
        assert len(block_audits) == 5

        for b in block_audits:
            assert RiskReasonCode.TRADING_FREQUENCY_EXCEEDED.value in b.violated_rules
