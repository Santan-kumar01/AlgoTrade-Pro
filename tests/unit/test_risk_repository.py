from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.models import RiskAuditLog, RiskPolicy, Transaction
from src.repositories.risk_repository import CompletedPositionLifecycle, RiskRepository


@pytest.fixture
def risk_repo():
    return RiskRepository()


@pytest.mark.asyncio
async def test_get_policy_for_user_with_user_policy(risk_repo):
    user_id = uuid4()
    mock_policy = RiskPolicy(user_id=user_id, is_global=False, is_active=True)

    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = mock_policy

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    policy = await risk_repo.get_policy_for_user(user_id, session)
    assert policy == mock_policy


@pytest.mark.asyncio
async def test_get_policy_for_user_fallback_to_global(risk_repo):
    user_id = uuid4()
    global_policy = RiskPolicy(user_id=None, is_global=True, is_active=True)

    # First query (user policy) returns None; second query (global policy) returns global_policy
    mock_result_none = MagicMock()
    mock_result_none.scalar_one_or_none.return_value = None

    mock_result_global = MagicMock()
    mock_result_global.scalar_one_or_none.return_value = global_policy

    session = MagicMock()
    session.execute = AsyncMock(side_effect=[mock_result_none, mock_result_global])

    policy = await risk_repo.get_policy_for_user(user_id, session)
    assert policy == global_policy


@pytest.mark.asyncio
async def test_get_global_policy(risk_repo):
    global_policy = RiskPolicy(user_id=None, is_global=True, is_active=True)
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = global_policy

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    policy = await risk_repo.get_global_policy(session)
    assert policy == global_policy


@pytest.mark.asyncio
async def test_create_policy_and_save_audit_log(risk_repo):
    session = MagicMock()
    session.add = MagicMock()

    policy = RiskPolicy(is_global=True)
    res_policy = await risk_repo.create_policy(policy, session)
    assert res_policy == policy
    session.add.assert_called_with(policy)

    audit_log = RiskAuditLog(
        user_id=uuid4(),
        wallet_id=uuid4(),
        asset_id=uuid4(),
        order_type="BUY",
        requested_quantity=Decimal("1"),
        requested_price=Decimal("100"),
        execution_price=Decimal("100"),
        total_notional=Decimal("100"),
        decision="ALLOW",
        violated_rules=[],
    )
    res_audit = await risk_repo.save_audit_log(audit_log, session)
    assert res_audit == audit_log
    session.add.assert_called_with(audit_log)


@pytest.mark.asyncio
async def test_get_trade_count_in_window(risk_repo):
    mock_result = MagicMock()
    mock_result.scalar_one.return_value = 7

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    count = await risk_repo.get_trade_count_in_window(uuid4(), 60, session)
    assert count == 7


@pytest.mark.asyncio
async def test_check_duplicate_order(risk_repo):
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = uuid4()

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    is_dup = await risk_repo.check_duplicate_order(
        wallet_id=uuid4(),
        asset_id=uuid4(),
        order_type="BUY",
        quantity=Decimal("1"),
        price=Decimal("100"),
        window_seconds=10,
        session=session,
    )
    assert is_dup is True

    # When window_seconds is 0, should immediately return False without querying
    is_dup_zero = await risk_repo.check_duplicate_order(
        wallet_id=uuid4(),
        asset_id=uuid4(),
        order_type="BUY",
        quantity=Decimal("1"),
        price=Decimal("100"),
        window_seconds=0,
        session=session,
    )
    assert is_dup_zero is False


@pytest.mark.asyncio
async def test_get_daily_net_realized_loss_weighted_avg_and_profit_offset(risk_repo):
    wallet_id = uuid4()
    asset_id = uuid4()
    now = datetime.now(timezone.utc)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # Yesterday: BUY 10 units @ $100 = $1,000
    tx1 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_type="BUY",
        quantity=Decimal("10.00000000"),
        price=Decimal("100.00000000"),
        total_amount=Decimal("1000.00000000"),
        created_at=start_of_day - timedelta(hours=5),
    )
    # Today: BUY 10 units @ $200 = $2,000 (total: 20 units, total cost $3,000, avg cost = $150)
    tx2 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_type="BUY",
        quantity=Decimal("10.00000000"),
        price=Decimal("200.00000000"),
        total_amount=Decimal("2000.00000000"),
        created_at=start_of_day + timedelta(hours=1),
    )
    # Today Trade 1: SELL 10 units @ $100 = $1,000.
    # Cost basis = 10 * 150 = $1,500. Realized PnL = 1,000 - 1,500 = -$500 (Loss of $500).
    # Remaining holdings: 10 units @ cost $1,500 (avg $150).
    tx3 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_type="SELL",
        quantity=Decimal("10.00000000"),
        price=Decimal("100.00000000"),
        total_amount=Decimal("1000.00000000"),
        created_at=start_of_day + timedelta(hours=2),
    )
    # Today Trade 2: SELL 5 units @ $180 = $900.
    # Cost basis = 5 * 150 = $750. Realized PnL = 900 - 750 = +$150 (Profit of $150).
    # Net realized loss today = -$500 + $150 = -$350 -> returns abs(-350) = 350.
    tx4 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_type="SELL",
        quantity=Decimal("5.00000000"),
        price=Decimal("180.00000000"),
        total_amount=Decimal("900.00000000"),
        created_at=start_of_day + timedelta(hours=3),
    )

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [tx1, tx2, tx3, tx4]

    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    net_loss = await risk_repo.get_daily_net_realized_loss(
        wallet_id=wallet_id,
        start_of_day_utc=start_of_day,
        session=session,
    )

    assert net_loss == Decimal("350.00000000")


@pytest.mark.asyncio
async def test_get_consecutive_losing_lifecycles(risk_repo):
    wallet_id = uuid4()
    asset1 = uuid4()
    asset2 = uuid4()
    now = datetime.now(timezone.utc)

    # Asset 1 Lifecycle 1 (Winning): BUY 5 @ 100, SELL 5 @ 120 -> +100
    t1 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset1,
        transaction_type="BUY",
        quantity=Decimal("5"),
        price=Decimal("100"),
        total_amount=Decimal("500"),
        created_at=now - timedelta(days=5),
    )
    t2 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset1,
        transaction_type="SELL",
        quantity=Decimal("5"),
        price=Decimal("120"),
        total_amount=Decimal("600"),
        created_at=now - timedelta(days=4),
    )

    # Asset 2 Lifecycle 1 (Losing): BUY 2 @ 200, SELL 2 @ 150 -> -100
    t3 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset2,
        transaction_type="BUY",
        quantity=Decimal("2"),
        price=Decimal("200"),
        total_amount=Decimal("400"),
        created_at=now - timedelta(days=3),
    )
    t4 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset2,
        transaction_type="SELL",
        quantity=Decimal("2"),
        price=Decimal("150"),
        total_amount=Decimal("300"),
        created_at=now - timedelta(days=2),
    )

    # Asset 1 Lifecycle 2 (Losing): BUY 10 @ 100, partial SELL 5 @ 50 (does not close!), SELL 5 @ 80 -> -350
    t5 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset1,
        transaction_type="BUY",
        quantity=Decimal("10"),
        price=Decimal("100"),
        total_amount=Decimal("1000"),
        created_at=now - timedelta(days=1),
    )
    t6 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset1,
        transaction_type="SELL",
        quantity=Decimal("5"),
        price=Decimal("50"),
        total_amount=Decimal("250"),
        created_at=now - timedelta(hours=5),
    )
    t7 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset1,
        transaction_type="SELL",
        quantity=Decimal("5"),
        price=Decimal("80"),
        total_amount=Decimal("400"),
        created_at=now - timedelta(hours=2),
    )

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [t1, t2, t3, t4, t5, t6, t7]

    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    consecutive_losses, latest_close = await risk_repo.get_consecutive_losing_lifecycles(
        wallet_id=wallet_id,
        session=session,
    )

    # We have 2 consecutive losing completed lifecycles (Asset 1 Lifecycle 2, Asset 2 Lifecycle 1)
    # The first one (Asset 1 Lifecycle 1) was winning, so streak stops at 2.
    assert consecutive_losses == 2
    assert latest_close == t7.created_at


@pytest.mark.asyncio
async def test_get_asset_average_cost_basis_weighted_avg_and_closed_positions(risk_repo):
    wallet_id = uuid4()
    open_asset = uuid4()
    closed_asset = uuid4()
    now = datetime.now(timezone.utc)

    # open_asset: BUY 2 @ 100 (=200), BUY 2 @ 200 (=400) -> avg 150
    # partial SELL 1 @ 250 -> remaining 3 units @ cost basis 450 (avg still 150)
    t1 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=open_asset,
        transaction_type="BUY",
        quantity=Decimal("2"),
        price=Decimal("100"),
        total_amount=Decimal("200"),
        created_at=now - timedelta(hours=4),
    )
    t2 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=open_asset,
        transaction_type="BUY",
        quantity=Decimal("2"),
        price=Decimal("200"),
        total_amount=Decimal("400"),
        created_at=now - timedelta(hours=3),
    )
    t3 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=open_asset,
        transaction_type="SELL",
        quantity=Decimal("1"),
        price=Decimal("250"),
        total_amount=Decimal("250"),
        created_at=now - timedelta(hours=2),
    )
    # closed_asset: BUY 5 @ 50, SELL 5 @ 60 -> 0 holdings (must not appear)
    t4 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=closed_asset,
        transaction_type="BUY",
        quantity=Decimal("5"),
        price=Decimal("50"),
        total_amount=Decimal("250"),
        created_at=now - timedelta(hours=2),
    )
    t5 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=closed_asset,
        transaction_type="SELL",
        quantity=Decimal("5"),
        price=Decimal("60"),
        total_amount=Decimal("300"),
        created_at=now - timedelta(hours=1),
    )

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [t1, t2, t3, t4, t5]
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars

    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    cost_map = await risk_repo.get_asset_average_cost_basis(wallet_id, session)
    assert open_asset in cost_map
    assert cost_map[open_asset] == Decimal("150")
    assert closed_asset not in cost_map


@pytest.mark.asyncio
async def test_daily_net_realized_loss_no_sells_today_returns_zero(risk_repo):
    wallet_id = uuid4()
    asset_id = uuid4()
    start_of_day = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)

    # Only BUY transactions today (any drop in market value is unrealized, not realized)
    tx1 = Transaction(
        id=uuid4(),
        wallet_id=wallet_id,
        asset_id=asset_id,
        transaction_type="BUY",
        quantity=Decimal("5.00000000"),
        price=Decimal("200.00000000"),
        total_amount=Decimal("1000.00000000"),
        created_at=start_of_day + timedelta(hours=2),
    )

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = [tx1]
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    net_loss = await risk_repo.get_daily_net_realized_loss(wallet_id, start_of_day, session)
    assert net_loss == Decimal("0")


@pytest.mark.asyncio
async def test_daily_net_realized_loss_single_and_multiple_losing_sells(risk_repo):
    wallet_id = uuid4()
    asset_a = uuid4()
    asset_b = uuid4()
    start_of_day = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)

    # Asset A: BUY 10 @ 100 (=1,000), SELL 4 @ 80 (=320, cost 400 => -80)
    # Asset B: BUY 2 @ 500 (=1,000), SELL 1 @ 350 (=350, cost 500 => -150)
    # Total realized loss = 230
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("10"),
            price=Decimal("100"),
            total_amount=Decimal("1000"),
            created_at=start_of_day - timedelta(days=1),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="BUY",
            quantity=Decimal("2"),
            price=Decimal("500"),
            total_amount=Decimal("1000"),
            created_at=start_of_day - timedelta(hours=2),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("4"),
            price=Decimal("80"),
            total_amount=Decimal("320"),
            created_at=start_of_day + timedelta(hours=1),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("350"),
            total_amount=Decimal("350"),
            created_at=start_of_day + timedelta(hours=3),
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    net_loss = await risk_repo.get_daily_net_realized_loss(wallet_id, start_of_day, session)
    assert net_loss == Decimal("230")


@pytest.mark.asyncio
async def test_daily_net_realized_loss_profit_exceeding_losses_returns_zero(risk_repo):
    wallet_id = uuid4()
    asset_a = uuid4()
    asset_b = uuid4()
    start_of_day = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)

    # Loss on Asset A: BUY 2 @ 100, SELL 2 @ 50 => -100
    # Profit on Asset B: BUY 2 @ 100, SELL 2 @ 250 => +300
    # Net realized PnL today = +200 => net realized loss = 0
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("2"),
            price=Decimal("100"),
            total_amount=Decimal("200"),
            created_at=start_of_day + timedelta(minutes=10),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("2"),
            price=Decimal("50"),
            total_amount=Decimal("100"),
            created_at=start_of_day + timedelta(minutes=20),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="BUY",
            quantity=Decimal("2"),
            price=Decimal("100"),
            total_amount=Decimal("200"),
            created_at=start_of_day + timedelta(minutes=30),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="SELL",
            quantity=Decimal("2"),
            price=Decimal("250"),
            total_amount=Decimal("500"),
            created_at=start_of_day + timedelta(minutes=40),
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    net_loss = await risk_repo.get_daily_net_realized_loss(wallet_id, start_of_day, session)
    assert net_loss == Decimal("0")


@pytest.mark.asyncio
async def test_daily_net_realized_loss_utc_midnight_boundaries_and_historical_cost_basis(
    risk_repo,
):
    wallet_id = uuid4()
    asset_id = uuid4()
    start_of_day = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)

    # Historical BUY (2 days ago): 4 @ 100 (=400)
    # Yesterday SELL 2 @ 10 (=20, cost 200 => -180 loss YESTERDAY, must NOT count today!)
    # Remaining: 2 @ cost 200 (avg 100)
    # Trade just before midnight (23:59:59.999999): BUY 2 @ 200 (=400) -> avg cost becomes (200+400)/4 = 150
    # Trade at exact UTC midnight (00:00:00.000000): SELL 2 @ 50 (=100, cost 300 => -200 loss TODAY!)
    # Trade next UTC midnight (next day 00:00:00): SELL 2 @ 1 (=2, cost 300 => -298 TOMORROW, must NOT count today!)
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY",
            quantity=Decimal("4"),
            price=Decimal("100"),
            total_amount=Decimal("400"),
            created_at=start_of_day - timedelta(days=2),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="SELL",
            quantity=Decimal("2"),
            price=Decimal("10"),
            total_amount=Decimal("20"),
            created_at=start_of_day - timedelta(seconds=10),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="BUY",
            quantity=Decimal("2"),
            price=Decimal("200"),
            total_amount=Decimal("400"),
            # Naive timestamp to verify UTC normalization safety
            created_at=datetime(2026, 12, 1, 23, 59, 59, 999999),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="SELL",
            quantity=Decimal("2"),
            price=Decimal("50"),
            total_amount=Decimal("100"),
            created_at=start_of_day,
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_id,
            transaction_type="SELL",
            quantity=Decimal("2"),
            price=Decimal("1"),
            total_amount=Decimal("2"),
            created_at=start_of_day + timedelta(days=1),
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    net_loss = await risk_repo.get_daily_net_realized_loss(wallet_id, start_of_day, session)
    assert net_loss == Decimal("200")


@pytest.mark.asyncio
async def test_consecutive_losing_lifecycles_partial_sell_and_open_positions_excluded(
    risk_repo,
):
    wallet_id = uuid4()
    asset_a = uuid4()
    asset_b = uuid4()
    now = datetime.now(timezone.utc)

    # Asset A: Completed losing lifecycle (1): BUY 4 @ 100 (=400), SELL 4 @ 75 (=300) -> -100
    # Asset B: Still OPEN losing position: BUY 10 @ 100 (=1,000), partial SELL 9 @ 10 (=90) -> remaining 1 unit!
    # Must ONLY count Asset A's 1 completed losing lifecycle; partial SELL / open position must NOT count.
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("4"),
            price=Decimal("100"),
            total_amount=Decimal("400"),
            created_at=now - timedelta(hours=5),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("4"),
            price=Decimal("75"),
            total_amount=Decimal("300"),
            created_at=now - timedelta(hours=4),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="BUY",
            quantity=Decimal("10"),
            price=Decimal("100"),
            total_amount=Decimal("1000"),
            created_at=now - timedelta(hours=3),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_b,
            transaction_type="SELL",
            quantity=Decimal("9"),
            price=Decimal("10"),
            total_amount=Decimal("90"),
            created_at=now - timedelta(hours=1),
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    count, latest_close = await risk_repo.get_consecutive_losing_lifecycles(wallet_id, session)
    assert count == 1
    assert latest_close == txs[1].created_at


@pytest.mark.asyncio
async def test_consecutive_losing_lifecycles_breakeven_with_repeating_decimals_resets_streak(
    risk_repo,
):
    wallet_id = uuid4()
    asset_a = uuid4()
    now = datetime.now(timezone.utc)

    # Prior completed losing lifecycle: BUY 1 @ 100, SELL 1 @ 80 (-20)
    # Subsequent breakeven lifecycle with non-terminating 1/3 avg cost:
    # BUY 1 @ 20 + BUY 2 @ 40 (= 100 total cost for 3 units; avg = 33.333...)
    # SELL 1 @ 40, SELL 1 @ 30, SELL 1 @ 30 (= 100 total proceeds -> EXACT breakeven = 0!)
    # Streak MUST reset to 0!
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("1"),
            price=Decimal("100"),
            total_amount=Decimal("100"),
            created_at=now - timedelta(hours=10),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("80"),
            total_amount=Decimal("80"),
            created_at=now - timedelta(hours=9),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("1"),
            price=Decimal("20"),
            total_amount=Decimal("20"),
            created_at=now - timedelta(hours=5),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="BUY",
            quantity=Decimal("2"),
            price=Decimal("40"),
            total_amount=Decimal("80"),
            created_at=now - timedelta(hours=4),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("40"),
            total_amount=Decimal("40"),
            created_at=now - timedelta(hours=3),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("30"),
            total_amount=Decimal("30"),
            created_at=now - timedelta(hours=2),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_a,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("30"),
            total_amount=Decimal("30"),
            created_at=now - timedelta(hours=1),
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    count, latest_close = await risk_repo.get_consecutive_losing_lifecycles(wallet_id, session)
    assert count == 0
    assert latest_close is None


@pytest.mark.asyncio
async def test_consecutive_losing_lifecycles_shared_timestamps_deterministic_tie_break(
    risk_repo,
):
    wallet_id = uuid4()
    asset_loss = uuid4()
    asset_win = uuid4()
    shared_close_ts = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)

    # Asset Loss opens and closes BEFORE Asset Win, even though both close at exact same timestamp!
    # Because Asset Win closed LAST in chronological sequence, streak resets to 0.
    txs = [
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_loss,
            transaction_type="BUY",
            quantity=Decimal("1"),
            price=Decimal("100"),
            total_amount=Decimal("100"),
            created_at=shared_close_ts - timedelta(minutes=10),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_win,
            transaction_type="BUY",
            quantity=Decimal("1"),
            price=Decimal("100"),
            total_amount=Decimal("100"),
            created_at=shared_close_ts - timedelta(minutes=5),
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_loss,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("50"),
            total_amount=Decimal("50"),
            created_at=shared_close_ts,
        ),
        Transaction(
            id=uuid4(),
            wallet_id=wallet_id,
            asset_id=asset_win,
            transaction_type="SELL",
            quantity=Decimal("1"),
            price=Decimal("150"),
            total_amount=Decimal("150"),
            created_at=shared_close_ts,
        ),
    ]

    mock_scalars = MagicMock()
    mock_scalars.all.return_value = txs
    mock_result = MagicMock()
    mock_result.scalars.return_value = mock_scalars
    session = MagicMock()
    session.execute = AsyncMock(return_value=mock_result)

    count, latest_close = await risk_repo.get_consecutive_losing_lifecycles(wallet_id, session)
    assert count == 0
    assert latest_close is None

    # Reverse close order at same timestamp: Win closes first, then Loss closes last -> streak = 1!
    txs_loss_last = [txs[0], txs[1], txs[3], txs[2]]
    mock_scalars.all.return_value = txs_loss_last
    count2, latest_close2 = await risk_repo.get_consecutive_losing_lifecycles(wallet_id, session)
    assert count2 == 1
    assert latest_close2 == shared_close_ts
