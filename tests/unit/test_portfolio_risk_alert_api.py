from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from src.api.deps import get_current_user
from src.core.database import get_db
from src.main import app
from src.models import User, Wallet
from src.services.portfolio_analytics_service import PortfolioAnalytics
from src.services.portfolio_risk_alert_service import RiskAlertSeverity


@pytest.mark.asyncio
async def test_authenticated_user_can_retrieve_portfolio_risk_alerts(
    monkeypatch,
):
    user_id = uuid4()
    wallet_id = uuid4()
    asset_id = uuid4()

    user = User(
        id=user_id,
        email="risk-alert@example.com",
        password_hash="argon2-hash",
    )
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("1500"),
        currency="USD",
    )
    analytics = PortfolioAnalytics(
        wallet_id=wallet_id,
        positions=(),
        currencies=(),
        concentration_ratio=Decimal("100"),
        concentration_threshold=Decimal("50"),
        is_concentrated=True,
        concentrated_positions=("AAPL",),
        risk_score=Decimal("100"),
        risk_level="HIGH",
        risk_factors=("AAPL represents 100% of portfolio value.",),
    )

    mock_wallet_repository = AsyncMock()
    mock_analytics_service = AsyncMock()
    mock_wallet_repository.get_wallet_by_user_id.return_value = wallet
    mock_analytics_service.get_analytics.return_value = analytics

    async def override_get_db():
        yield AsyncMock()

    async def override_current_user():
        return user

    monkeypatch.setattr(
        "src.api.portfolio.wallet_repository",
        mock_wallet_repository,
    )
    monkeypatch.setattr(
        "src.api.portfolio.portfolio_analytics_service",
        mock_analytics_service,
    )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/portfolio/risk-alerts",
                json={
                    "market_prices": [
                        {
                            "asset_id": str(asset_id),
                            "market_price": "175",
                        }
                    ]
                },
            )

        assert response.status_code == 200
        body = response.json()
        assert body["wallet_id"] == str(wallet_id)
        assert len(body["alerts"]) == 1
        assert body["alerts"][0]["severity"] == RiskAlertSeverity.CRITICAL.value
        assert body["alerts"][0]["risk_score"] == "100"
        assert body["alerts"][0]["risk_level"] == "HIGH"
        assert body["alerts"][0]["risk_factors"] == [
            "AAPL represents 100% of portfolio value."
        ]

        mock_wallet_repository.get_wallet_by_user_id.assert_awaited_once()
        mock_analytics_service.get_analytics.assert_awaited_once()

    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_returns_404_when_wallet_missing(
    monkeypatch,
):
    user = User(
        id=uuid4(),
        email="missing-wallet@example.com",
        password_hash="argon2-hash",
    )

    mock_wallet_repository = AsyncMock()
    mock_analytics_service = AsyncMock()
    mock_wallet_repository.get_wallet_by_user_id.return_value = None

    async def override_get_db():
        yield AsyncMock()

    async def override_current_user():
        return user

    monkeypatch.setattr(
        "src.api.portfolio.wallet_repository",
        mock_wallet_repository,
    )
    monkeypatch.setattr(
        "src.api.portfolio.portfolio_analytics_service",
        mock_analytics_service,
    )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/portfolio/risk-alerts",
                json={"market_prices": []},
            )

        assert response.status_code == 404
        assert response.json()["detail"] == "Wallet not found."
        mock_analytics_service.get_analytics.assert_not_awaited()

    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_returns_422_for_invalid_market_prices(
    monkeypatch,
):
    user_id = uuid4()
    wallet = Wallet(
        id=uuid4(),
        user_id=user_id,
        balance=Decimal("1500"),
        currency="USD",
    )
    user = User(
        id=user_id,
        email="invalid-risk-price@example.com",
        password_hash="argon2-hash",
    )

    mock_wallet_repository = AsyncMock()
    mock_analytics_service = AsyncMock()
    mock_wallet_repository.get_wallet_by_user_id.return_value = wallet

    from src.services.portfolio_analytics_service import (
        MarketPriceValidationError,
    )

    mock_analytics_service.get_analytics.side_effect = (
        MarketPriceValidationError("Invalid market price")
    )

    async def override_get_db():
        yield AsyncMock()

    async def override_current_user():
        return user

    monkeypatch.setattr(
        "src.api.portfolio.wallet_repository",
        mock_wallet_repository,
    )
    monkeypatch.setattr(
        "src.api.portfolio.portfolio_analytics_service",
        mock_analytics_service,
    )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/portfolio/risk-alerts",
                json={"market_prices": []},
            )

        assert response.status_code == 422
        assert response.json()["detail"] == "Invalid market price data."
        mock_analytics_service.get_analytics.assert_awaited_once()

    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_returns_500_for_analytics_failure(
    monkeypatch,
):
    user_id = uuid4()
    wallet = Wallet(
        id=uuid4(),
        user_id=user_id,
        balance=Decimal("1500"),
        currency="USD",
    )
    user = User(
        id=user_id,
        email="analytics-failure@example.com",
        password_hash="argon2-hash",
    )

    mock_wallet_repository = AsyncMock()
    mock_analytics_service = AsyncMock()
    mock_wallet_repository.get_wallet_by_user_id.return_value = wallet
    mock_analytics_service.get_analytics.side_effect = ValueError(
        "Internal calculation detail"
    )

    async def override_get_db():
        yield AsyncMock()

    async def override_current_user():
        return user

    monkeypatch.setattr(
        "src.api.portfolio.wallet_repository",
        mock_wallet_repository,
    )
    monkeypatch.setattr(
        "src.api.portfolio.portfolio_analytics_service",
        mock_analytics_service,
    )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/portfolio/risk-alerts",
                json={"market_prices": []},
            )

        assert response.status_code == 500
        assert response.json()["detail"] == (
            "Unable to calculate portfolio analytics."
        )

    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_rejects_missing_token():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/portfolio/risk-alerts",
            json={"market_prices": []},
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_rejects_invalid_token():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/portfolio/risk-alerts",
            json={"market_prices": []},
            headers={"Authorization": "Bearer invalid-token"},
        )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_portfolio_risk_alerts_returns_empty_list_when_risk_score_is_none(
    monkeypatch,
):
    user_id = uuid4()
    wallet_id = uuid4()

    user = User(
        id=user_id,
        email="empty-alerts@example.com",
        password_hash="argon2-hash",
    )
    wallet = Wallet(
        id=wallet_id,
        user_id=user_id,
        balance=Decimal("0"),
        currency="USD",
    )
    analytics = PortfolioAnalytics(
        wallet_id=wallet_id,
        positions=(),
        currencies=(),
        concentration_ratio=Decimal("0"),
        concentration_threshold=Decimal("50"),
        is_concentrated=False,
        concentrated_positions=(),
        risk_score=None,
        risk_level="LOW",
        risk_factors=(),
    )

    mock_wallet_repository = AsyncMock()
    mock_analytics_service = AsyncMock()
    mock_wallet_repository.get_wallet_by_user_id.return_value = wallet
    mock_analytics_service.get_analytics.return_value = analytics

    async def override_get_db():
        yield AsyncMock()

    async def override_current_user():
        return user

    monkeypatch.setattr(
        "src.api.portfolio.wallet_repository",
        mock_wallet_repository,
    )
    monkeypatch.setattr(
        "src.api.portfolio.portfolio_analytics_service",
        mock_analytics_service,
    )

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/portfolio/risk-alerts",
                json={"market_prices": []},
            )

        assert response.status_code == 200
        assert response.json()["wallet_id"] == str(wallet_id)
        assert response.json()["alerts"] == []
        mock_analytics_service.get_analytics.assert_awaited_once()

    finally:
        app.dependency_overrides.clear()
