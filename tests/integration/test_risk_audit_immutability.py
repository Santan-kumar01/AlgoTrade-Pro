from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.models import RiskAuditLog
from src.schemas.risk import RiskDecision


@pytest.mark.asyncio
async def test_audit_log_insert_succeeds(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify that normal audit log INSERT operations succeed."""
    user, wallet = trading_user
    audit_id = uuid4()

    async with db_session_factory() as session:
        audit_record = RiskAuditLog(
            id=audit_id,
            user_id=user.id,
            wallet_id=wallet.id,
            asset_id=trading_asset.id,
            order_type="BUY",
            requested_quantity=Decimal("1.00000000"),
            requested_price=Decimal("100.00000000"),
            execution_price=Decimal("100.00000000"),
            total_notional=Decimal("100.00000000"),
            decision=RiskDecision.ALLOW.value,
            violated_rules=[],
            risk_metadata={"test": "immutability_insert"},
        )
        session.add(audit_record)
        await session.commit()

    async with db_session_factory() as verification_session:
        saved_audit = await verification_session.get(RiskAuditLog, audit_id)
        assert saved_audit is not None
        assert saved_audit.decision == RiskDecision.ALLOW.value
        assert saved_audit.total_notional == Decimal("100.00000000")


@pytest.mark.asyncio
async def test_audit_log_update_blocked_by_database_trigger(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify that UPDATE operations on risk_audit_logs are rejected by the PostgreSQL trigger.

    Security Note:
    This trigger operates at the PostgreSQL engine level to prevent updates from application
    sessions or standard queries. Superusers or database administrators with ALTER TABLE /
    DISABLE TRIGGER privileges can technically alter or bypass triggers; in enterprise
    compliance environments, role-level REVOKE UPDATE permissions should also be applied.
    """
    user, wallet = trading_user
    audit_id = uuid4()

    async with db_session_factory() as session:
        audit_record = RiskAuditLog(
            id=audit_id,
            user_id=user.id,
            wallet_id=wallet.id,
            asset_id=trading_asset.id,
            order_type="BUY",
            requested_quantity=Decimal("1.00000000"),
            requested_price=Decimal("100.00000000"),
            execution_price=Decimal("100.00000000"),
            total_notional=Decimal("100.00000000"),
            decision=RiskDecision.BLOCK.value,
            violated_rules=["ORDER_NOTIONAL_EXCEEDED"],
            risk_metadata={"test": "immutability_update"},
        )
        session.add(audit_record)
        await session.commit()

    # Attempt to update the decision from BLOCK to ALLOW
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session_factory() as update_session:
            await update_session.execute(
                text("UPDATE risk_audit_logs SET decision = 'ALLOW' WHERE id = :audit_id"),
                {"audit_id": audit_id},
            )
            await update_session.commit()

    assert "Risk audit records are immutable" in str(exc_info.value)

    # Verify record remained unchanged
    async with db_session_factory() as verification_session:
        saved_audit = await verification_session.get(RiskAuditLog, audit_id)
        assert saved_audit is not None
        assert saved_audit.decision == RiskDecision.BLOCK.value


@pytest.mark.asyncio
async def test_audit_log_delete_blocked_by_database_trigger(
    db_session_factory,
    trading_user,
    trading_asset,
):
    """Verify that DELETE operations on risk_audit_logs are rejected by the PostgreSQL trigger."""
    user, wallet = trading_user
    audit_id = uuid4()

    async with db_session_factory() as session:
        audit_record = RiskAuditLog(
            id=audit_id,
            user_id=user.id,
            wallet_id=wallet.id,
            asset_id=trading_asset.id,
            order_type="BUY",
            requested_quantity=Decimal("1.00000000"),
            requested_price=Decimal("100.00000000"),
            execution_price=Decimal("100.00000000"),
            total_notional=Decimal("100.00000000"),
            decision=RiskDecision.WARN.value,
            violated_rules=[],
            risk_metadata={"test": "immutability_delete"},
        )
        session.add(audit_record)
        await session.commit()

    # Attempt to delete the audit record
    with pytest.raises(DBAPIError) as exc_info:
        async with db_session_factory() as delete_session:
            await delete_session.execute(
                text("DELETE FROM risk_audit_logs WHERE id = :audit_id"),
                {"audit_id": audit_id},
            )
            await delete_session.commit()

    assert "Risk audit records are immutable" in str(exc_info.value)

    # Verify record still exists
    async with db_session_factory() as verification_session:
        saved_audit = await verification_session.get(RiskAuditLog, audit_id)
        assert saved_audit is not None
        assert saved_audit.id == audit_id
