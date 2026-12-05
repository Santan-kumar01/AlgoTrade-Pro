from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.sql import Select

from src.models import LedgerAudit
from src.repositories.ledger_audit_repository import LedgerAuditRepository


def make_audit(*, wallet_id=None, status="pending"):
    return LedgerAudit(
        wallet_id=wallet_id or uuid4(),
        status=status,
        transactions_checked=0,
    )


@pytest.mark.asyncio
async def test_create_adds_audit_and_flushes():
    audit = make_audit()
    session = MagicMock()
    session.flush = AsyncMock()

    repository = LedgerAuditRepository()

    returned = await repository.create(audit, session)

    assert returned is audit
    session.add.assert_called_once_with(audit)
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_by_id_returns_audit():
    audit_id = uuid4()
    audit = make_audit()

    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = audit
    session.execute = AsyncMock(return_value=result)

    repository = LedgerAuditRepository()

    returned = await repository.get_by_id(audit_id, session)

    assert returned is audit
    statement = session.execute.await_args.args[0]
    assert isinstance(statement, Select)
    assert "ledger_audits.id" in str(statement)


@pytest.mark.asyncio
async def test_get_by_id_returns_none_when_missing():
    session = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)

    repository = LedgerAuditRepository()

    returned = await repository.get_by_id(uuid4(), session)

    assert returned is None


@pytest.mark.asyncio
async def test_list_for_wallet_filters_by_wallet_id():
    wallet_id = uuid4()
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = LedgerAuditRepository()

    returned = await repository.list_for_wallet(wallet_id, session)

    statement = session.execute.await_args.args[0]

    assert isinstance(statement, Select)
    assert returned == []
    assert "wallet_id" in str(statement)


@pytest.mark.asyncio
async def test_list_for_wallet_applies_status_filter_case_insensitively():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = LedgerAuditRepository()

    await repository.list_for_wallet(
        uuid4(),
        session,
        status="FAILED",
    )

    statement = session.execute.await_args.args[0]

    assert "failed" in str(statement.compile().params.values())


@pytest.mark.asyncio
async def test_list_for_wallet_applies_pagination():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = LedgerAuditRepository()

    await repository.list_for_wallet(
        uuid4(),
        session,
        limit=25,
        offset=10,
    )

    statement = session.execute.await_args.args[0]

    assert statement._limit_clause.value == 25
    assert statement._offset_clause.value == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 501, -1])
async def test_list_for_wallet_rejects_invalid_limit(limit):
    repository = LedgerAuditRepository()

    with pytest.raises(ValueError, match="Limit must be between 1 and 500"):
        await repository.list_for_wallet(
            uuid4(),
            MagicMock(),
            limit=limit,
        )


@pytest.mark.asyncio
async def test_list_for_wallet_rejects_negative_offset():
    repository = LedgerAuditRepository()

    with pytest.raises(ValueError, match="Offset cannot be negative"):
        await repository.list_for_wallet(
            uuid4(),
            MagicMock(),
            offset=-1,
        )


@pytest.mark.asyncio
async def test_list_for_wallet_rejects_invalid_status():
    repository = LedgerAuditRepository()

    with pytest.raises(ValueError, match="Invalid ledger audit status"):
        await repository.list_for_wallet(
            uuid4(),
            MagicMock(),
            status="UNKNOWN",
        )


@pytest.mark.asyncio
async def test_list_for_wallet_accepts_all_valid_statuses():
    repository = LedgerAuditRepository()

    for status in ("pending", "passed", "failed"):
        session = MagicMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result)

        returned = await repository.list_for_wallet(
            uuid4(),
            session,
            status=status,
        )

        assert returned == []
