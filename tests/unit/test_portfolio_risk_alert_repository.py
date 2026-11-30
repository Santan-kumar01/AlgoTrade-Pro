from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.sql import Select

from src.models import PortfolioRiskAlert
from src.repositories.portfolio_risk_alert_repository import (
    PortfolioRiskAlertRepository,
)


def make_alert(
    *,
    wallet_id=None,
    severity="WARNING",
):
    return PortfolioRiskAlert(
        alert_id="test-alert-001",
        wallet_id=wallet_id or uuid4(),
        severity=severity,
        risk_score=Decimal("35.50"),
        risk_level="MEDIUM",
        message="Portfolio concentration risk detected.",
        risk_factors=["High asset concentration"],
    )


@pytest.mark.asyncio
async def test_create_adds_alert_and_flushes():
    alert = make_alert()
    session = MagicMock()
    session.flush = AsyncMock()

    repository = PortfolioRiskAlertRepository()

    returned = await repository.create(alert, session)

    assert returned is alert
    session.add.assert_called_once_with(alert)
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_many_adds_and_flushes_all_alerts():
    alerts = [
        make_alert(severity="WARNING"),
        make_alert(severity="CRITICAL"),
    ]
    session = MagicMock()
    session.flush = AsyncMock()

    repository = PortfolioRiskAlertRepository()

    returned = await repository.create_many(alerts, session)

    assert returned == alerts
    session.add_all.assert_called_once_with(alerts)
    session.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_many_returns_empty_list_without_flushing():
    session = MagicMock()
    session.flush = AsyncMock()

    repository = PortfolioRiskAlertRepository()

    returned = await repository.create_many([], session)

    assert returned == []
    session.add_all.assert_not_called()
    session.flush.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_by_wallet_filters_by_wallet_id():
    wallet_id = uuid4()
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = PortfolioRiskAlertRepository()

    returned = await repository.get_by_wallet(wallet_id, session)

    statement = session.execute.await_args.args[0]

    assert isinstance(statement, Select)
    assert returned == []
    assert "wallet_id" in str(statement)


@pytest.mark.asyncio
async def test_get_by_wallet_applies_severity_filter():
    wallet_id = uuid4()
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = PortfolioRiskAlertRepository()

    await repository.get_by_wallet(
        wallet_id,
        session,
        severity="critical",
    )

    statement = session.execute.await_args.args[0]

    assert "CRITICAL" in str(statement.compile().params.values())


@pytest.mark.asyncio
async def test_get_by_wallet_applies_date_filters():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    start_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end_at = datetime(2026, 2, 1, tzinfo=timezone.utc)

    repository = PortfolioRiskAlertRepository()

    await repository.get_by_wallet(
        uuid4(),
        session,
        start_at=start_at,
        end_at=end_at,
    )

    statement = session.execute.await_args.args[0]

    assert isinstance(statement, Select)
    assert "created_at" in str(statement)


@pytest.mark.asyncio
async def test_get_by_wallet_applies_pagination():
    session = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result)

    repository = PortfolioRiskAlertRepository()

    await repository.get_by_wallet(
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
async def test_get_by_wallet_rejects_invalid_limit(limit):
    repository = PortfolioRiskAlertRepository()

    with pytest.raises(ValueError, match="Limit must be between 1 and 500"):
        await repository.get_by_wallet(
            uuid4(),
            MagicMock(),
            limit=limit,
        )


@pytest.mark.asyncio
async def test_get_by_wallet_rejects_negative_offset():
    repository = PortfolioRiskAlertRepository()

    with pytest.raises(ValueError, match="Offset cannot be negative"):
        await repository.get_by_wallet(
            uuid4(),
            MagicMock(),
            offset=-1,
        )


@pytest.mark.asyncio
async def test_get_by_wallet_rejects_invalid_severity():
    repository = PortfolioRiskAlertRepository()

    with pytest.raises(ValueError, match="Invalid alert severity"):
        await repository.get_by_wallet(
            uuid4(),
            MagicMock(),
            severity="UNKNOWN",
        )


@pytest.mark.asyncio
async def test_get_by_wallet_rejects_invalid_date_range():
    repository = PortfolioRiskAlertRepository()

    start_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
    end_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="start_at cannot be after end_at"):
        await repository.get_by_wallet(
            uuid4(),
            MagicMock(),
            start_at=start_at,
            end_at=end_at,
        )
