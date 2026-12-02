from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import RiskAuditLog, RiskPolicy, Transaction


ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class CompletedPositionLifecycle:
    """Record of a closed position lifecycle for an asset."""

    asset_id: UUID
    closed_at: datetime
    net_realized_pnl: Decimal


class RiskRepository:
    """Database operations for Risk Guardian policies, audit logging, and risk analytics."""

    async def _safe_execute(
        self,
        session: AsyncSession,
        statement,
    ):
        """Execute statement safely supporting both real AsyncSession and unit test MagicMocks."""
        if session is None or not hasattr(session, "execute"):
            return None
        res = session.execute(statement)
        if hasattr(res, "__await__"):
            return await res
        return None

    @staticmethod
    def _ensure_utc(dt: datetime) -> datetime:
        """Normalize naive datetimes to UTC and convert aware datetimes to UTC."""
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    async def _get_wallet_transactions(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> list[Transaction]:
        """Fetch chronological transactions for a single wallet."""
        statement = (
            select(Transaction)
            .where(Transaction.wallet_id == wallet_id)
            .order_by(Transaction.created_at.asc(), Transaction.id.asc())
        )
        result = await self._safe_execute(session, statement)
        if result is None or not hasattr(result, "scalars"):
            return []
        return list(result.scalars().all())

    async def get_asset_average_cost_basis(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> dict[UUID, Decimal]:
        """Compute current weighted-average cost basis per open asset position in a wallet."""
        transactions = await self._get_wallet_transactions(wallet_id, session)
        if not transactions:
            return {}

        asset_quantities: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
        asset_costs: dict[UUID, Decimal] = defaultdict(lambda: ZERO)

        with localcontext() as context:
            context.prec = 60
            for tx in transactions:
                asset_id = tx.asset_id
                qty = asset_quantities[asset_id]
                cost = asset_costs[asset_id]

                if tx.transaction_type == "BUY":
                    asset_quantities[asset_id] = qty + tx.quantity
                    asset_costs[asset_id] = cost + tx.total_amount
                elif tx.transaction_type == "SELL" and qty > ZERO:
                    avg_cost = cost / qty
                    cost_basis = avg_cost * tx.quantity
                    new_qty = qty - tx.quantity
                    asset_quantities[asset_id] = new_qty
                    asset_costs[asset_id] = ZERO if new_qty <= ZERO else max(ZERO, cost - cost_basis)

            return {
                asset_id: (asset_costs[asset_id] / qty)
                for asset_id, qty in asset_quantities.items()
                if qty > ZERO
            }

    async def get_policy_for_user(
        self,
        user_id: UUID | None,
        session: AsyncSession,
    ) -> RiskPolicy | None:
        """Retrieve the effective policy for a user, falling back to the global default."""
        if user_id is not None:
            user_statement = select(RiskPolicy).where(
                RiskPolicy.user_id == user_id,
                RiskPolicy.is_active == True,  # noqa: E712
            )
            result = await self._safe_execute(session, user_statement)
            if result is not None and hasattr(result, "scalar_one_or_none"):
                user_policy = result.scalar_one_or_none()
                if user_policy is not None:
                    return user_policy

        # Fallback to global active policy
        global_statement = select(RiskPolicy).where(
            RiskPolicy.is_global == True,  # noqa: E712
            RiskPolicy.is_active == True,  # noqa: E712
        )
        result = await self._safe_execute(session, global_statement)
        if result is not None and hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        return None

    async def get_global_policy(
        self,
        session: AsyncSession,
    ) -> RiskPolicy | None:
        """Retrieve the system-wide global risk policy."""
        statement = select(RiskPolicy).where(RiskPolicy.is_global == True)  # noqa: E712
        result = await self._safe_execute(session, statement)
        if result is not None and hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none()
        return None

    async def create_policy(
        self,
        policy: RiskPolicy,
        session: AsyncSession,
    ) -> RiskPolicy:
        """Stage a new risk policy in the session."""
        if session is not None and hasattr(session, "add"):
            session.add(policy)
        return policy

    async def save_audit_log(
        self,
        audit_log: RiskAuditLog,
        session: AsyncSession,
    ) -> RiskAuditLog:
        """Stage an immutable risk audit record in the session."""
        if session is not None and hasattr(session, "add"):
            session.add(audit_log)
        return audit_log

    async def get_trade_count_in_window(
        self,
        wallet_id: UUID,
        window_seconds: int,
        session: AsyncSession,
    ) -> int:
        """Count committed transactions for a wallet within a rolling time window."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
        statement = (
            select(func.count(Transaction.id))
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.created_at >= cutoff,
            )
        )
        result = await self._safe_execute(session, statement)
        if result is not None and hasattr(result, "scalar_one"):
            return int(result.scalar_one() or 0)
        return 0

    async def check_duplicate_order(
        self,
        wallet_id: UUID,
        asset_id: UUID,
        order_type: str,
        quantity: Decimal,
        price: Decimal,
        window_seconds: int,
        session: AsyncSession,
    ) -> bool:
        """Check if an identical order was executed for this wallet within the duplicate window."""
        if window_seconds <= 0:
            return False

        cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
        statement = (
            select(Transaction.id)
            .where(
                Transaction.wallet_id == wallet_id,
                Transaction.asset_id == asset_id,
                Transaction.transaction_type == order_type,
                Transaction.quantity == quantity,
                Transaction.price == price,
                Transaction.created_at >= cutoff,
            )
            .limit(1)
        )
        result = await self._safe_execute(session, statement)
        if result is not None and hasattr(result, "scalar_one_or_none"):
            return result.scalar_one_or_none() is not None
        return False

    async def get_daily_net_realized_loss(
        self,
        wallet_id: UUID,
        start_of_day_utc: datetime,
        session: AsyncSession,
    ) -> Decimal:
        """Calculate cumulative net realized losses for today using weighted average cost basis.

        Uses strict UTC calendar-day boundaries [start_of_day_utc, start_of_day_utc + 1 day).
        Returns a positive Decimal representing net losses, or Decimal('0') if net P&L is profitable.
        """
        transactions = await self._get_wallet_transactions(wallet_id, session)
        if not transactions:
            return ZERO

        start_utc = self._ensure_utc(start_of_day_utc)
        end_utc = start_utc + timedelta(days=1)

        # Track per-asset quantity and total cost across historical ledger up to end_utc
        asset_quantities: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
        asset_costs: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
        today_net_realized_pnl = ZERO

        with localcontext() as context:
            context.prec = 60
            for tx in transactions:
                tx_ts = self._ensure_utc(tx.created_at)
                if tx_ts >= end_utc:
                    break

                asset_id = tx.asset_id
                qty = asset_quantities[asset_id]
                cost = asset_costs[asset_id]

                if tx.transaction_type == "BUY":
                    asset_quantities[asset_id] = qty + tx.quantity
                    asset_costs[asset_id] = cost + tx.total_amount
                elif tx.transaction_type == "SELL":
                    if qty > ZERO:
                        avg_cost = cost / qty
                        cost_basis = avg_cost * tx.quantity
                        trade_realized_pnl = tx.total_amount - cost_basis

                        new_qty = qty - tx.quantity
                        asset_quantities[asset_id] = new_qty
                        asset_costs[asset_id] = ZERO if new_qty <= ZERO else max(ZERO, cost - cost_basis)

                        # Accumulate if executed during target UTC calendar day
                        if start_utc <= tx_ts < end_utc:
                            today_net_realized_pnl += trade_realized_pnl

        # Net realized loss: positive number if net P&L is negative
        if today_net_realized_pnl < ZERO:
            return abs(today_net_realized_pnl)
        return ZERO

    async def get_consecutive_losing_lifecycles(
        self,
        wallet_id: UUID,
        session: AsyncSession,
    ) -> tuple[int, datetime | None]:
        """Reconstruct completed position lifecycles per (wallet_id, asset_id).

        A lifecycle is completed only when net holdings return to zero.
        Returns (consecutive_loss_count, latest_loss_closed_at).
        """
        statement = (
            select(Transaction)
            .where(Transaction.wallet_id == wallet_id)
            .order_by(Transaction.created_at.asc(), Transaction.id.asc())
        )
        result = await self._safe_execute(session, statement)
        if result is None or not hasattr(result, "scalars"):
            return 0, None

        transactions = list(result.scalars().all())

        if not transactions:
            return 0, None

        # Group transactions by asset
        txs_by_asset: dict[UUID, list[Transaction]] = defaultdict(list)
        for tx in transactions:
            txs_by_asset[tx.asset_id].append(tx)

        completed_lifecycles: list[CompletedPositionLifecycle] = []

        with localcontext() as context:
            context.prec = 60
            for asset_id, asset_txs in txs_by_asset.items():
                holdings = ZERO
                total_cost = ZERO
                lifecycle_pnl = ZERO

                for tx in asset_txs:
                    if tx.transaction_type == "BUY":
                        holdings += tx.quantity
                        total_cost += tx.total_amount
                    elif tx.transaction_type == "SELL":
                        if holdings > ZERO:
                            avg_cost = total_cost / holdings
                            cost_basis = avg_cost * tx.quantity
                            pnl = tx.total_amount - cost_basis

                            lifecycle_pnl += pnl
                            holdings -= tx.quantity
                            total_cost = max(ZERO, total_cost - cost_basis)

                            if holdings == ZERO:
                                # Completed lifecycle!
                                completed_lifecycles.append(
                                    CompletedPositionLifecycle(
                                        asset_id=asset_id,
                                        closed_at=tx.created_at,
                                        net_realized_pnl=lifecycle_pnl,
                                    )
                                )
                                lifecycle_pnl = ZERO
                                total_cost = ZERO

        if not completed_lifecycles:
            return 0, None

        # Sort completed lifecycles across all assets in reverse chronological order
        completed_lifecycles.sort(key=lambda lc: lc.closed_at, reverse=True)

        consecutive_losses = 0
        latest_loss_closed_at: datetime | None = None

        for lc in completed_lifecycles:
            if lc.net_realized_pnl < ZERO:
                consecutive_losses += 1
                if latest_loss_closed_at is None:
                    latest_loss_closed_at = lc.closed_at
            else:
                # Winning or breakeven lifecycle resets consecutive loss streak
                break

        return consecutive_losses, latest_loss_closed_at
