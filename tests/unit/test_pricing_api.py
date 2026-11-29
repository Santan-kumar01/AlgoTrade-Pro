from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from src.api.pricing import get_pricing_service
from src.main import app
from src.schemas.pricing import PriceResponse


@pytest.mark.asyncio
async def test_get_asset_price_success():
    """Verify GET /api/v1/prices/{symbol} returns 200 and quote payload."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices/BTC")

    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "BTC"
    assert "price" in data
    assert Decimal(data["price"]) > Decimal("0")
    assert data["currency"] == "USD"
    assert "timestamp" in data
    assert data["source"] in {"alpha_vantage", "fallback", "cache"}


@pytest.mark.asyncio
async def test_get_asset_price_invalid_symbol_length():
    """Verify GET /api/v1/prices/{symbol} returns 400 for symbols exceeding max length."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices/VERYLONGSYMBOLNAME")

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid asset symbol format."


@pytest.mark.asyncio
async def test_get_asset_price_symbol_trimmed_and_uppercase():
    """Verify symbol is normalized to uppercase and whitespace trimmed."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices/aapl")

    assert response.status_code == 200
    assert response.json()["symbol"] == "AAPL"


@pytest.mark.asyncio
async def test_get_multiple_asset_prices_default():
    """Verify GET /api/v1/prices returns default watchlist quotes."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices")

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 5
    symbols = {item["symbol"] for item in data}
    assert symbols == {"BTC", "ETH", "AAPL", "MSFT", "GOOGL"}


@pytest.mark.asyncio
async def test_get_multiple_asset_prices_custom_symbols():
    """Verify GET /api/v1/prices with custom query parameters."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices?symbols=ETH&symbols=SOL")

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    symbols = {item["symbol"] for item in data}
    assert symbols == {"ETH", "SOL"}


@pytest.mark.asyncio
async def test_get_multiple_asset_prices_empty_query():
    """Verify GET /api/v1/prices returns empty list when whitespace-only symbols passed."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/prices?symbols=%20&symbols=")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.asyncio
async def test_pricing_api_service_dependency_override():
    """Verify route uses dependency-injected PricingService."""
    mock_service = AsyncMock()
    mock_service.get_price.return_value = PriceResponse(
        symbol="MOCK",
        price=Decimal("999.99"),
        currency="USD",
        source="mock_test",
    )

    app.dependency_overrides[get_pricing_service] = lambda: mock_service
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/api/v1/prices/MOCK")

        assert response.status_code == 200
        data = response.json()
        assert data["symbol"] == "MOCK"
        assert Decimal(data["price"]) == Decimal("999.99")
        assert data["source"] == "mock_test"
    finally:
        app.dependency_overrides.pop(get_pricing_service, None)
