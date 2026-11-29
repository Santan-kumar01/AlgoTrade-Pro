from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from src.schemas.pricing import PriceResponse
from src.services.pricing_service import PricingService


@pytest.mark.asyncio
async def test_pricing_service_fallback_when_no_api_key():
    """Verify PricingService returns deterministic fallback quote when no API key configured."""
    service = PricingService(api_key=None)
    response = await service.get_price("BTC")

    assert isinstance(response, PriceResponse)
    assert response.symbol == "BTC"
    assert response.price == Decimal("65000.00000000")
    assert response.currency == "USD"
    assert response.source == "fallback"


@pytest.mark.asyncio
async def test_pricing_service_parses_alpha_vantage_response():
    """Verify PricingService correctly parses valid Alpha Vantage GLOBAL_QUOTE payload."""
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "Global Quote": {
            "01. symbol": "AAPL",
            "05. price": "195.50000000",
        }
    }
    mock_client.get.return_value = mock_resp

    service = PricingService(client=mock_client, api_key="test-api-key")
    response = await service.get_price("AAPL")

    assert response.symbol == "AAPL"
    assert response.price == Decimal("195.50000000")
    assert response.source == "alpha_vantage"
    mock_client.get.assert_awaited_once()


@pytest.mark.asyncio
async def test_pricing_service_cache_hit():
    """Verify repeated queries within cache TTL return cached price without extra network calls."""
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "Global Quote": {
            "05. price": "3600.00000000",
        }
    }
    mock_client.get.return_value = mock_resp

    service = PricingService(client=mock_client, api_key="test-api-key", cache_ttl_seconds=300)

    # 1. First call queries external API
    res1 = await service.get_price("ETH")
    assert res1.price == Decimal("3600.00000000")
    assert res1.source == "alpha_vantage"
    assert mock_client.get.await_count == 1

    # 2. Second call served from cache
    res2 = await service.get_price("ETH")
    assert res2.price == Decimal("3600.00000000")
    assert res2.source == "cache"
    assert mock_client.get.await_count == 1  # No second external call


@pytest.mark.asyncio
async def test_pricing_service_handles_rate_limit_with_fallback():
    """Verify Alpha Vantage rate-limit response gracefully falls back without throwing."""
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "Note": "Thank you for using Alpha Vantage! Standard call frequency is 5 calls per minute."
    }
    mock_client.get.return_value = mock_resp

    service = PricingService(client=mock_client, api_key="test-api-key")
    response = await service.get_price("MSFT")

    assert response.symbol == "MSFT"
    assert response.price == Decimal("420.00000000")
    assert response.source == "fallback"


@pytest.mark.asyncio
async def test_pricing_service_handles_network_timeout():
    """Verify network timeout on external API falls back gracefully."""
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.get.side_effect = httpx.TimeoutException("Connection timed out after 5.0s")

    service = PricingService(client=mock_client, api_key="test-api-key")
    response = await service.get_price("GOOGL")

    assert response.symbol == "GOOGL"
    assert response.price == Decimal("175.00000000")
    assert response.source == "fallback"


@pytest.mark.asyncio
async def test_pricing_service_batch_get_prices():
    """Verify get_prices queries multiple symbols concurrently."""
    service = PricingService(api_key=None)
    responses = await service.get_prices(["BTC", "ETH", "SOL"])

    assert len(responses) == 3
    symbols = {r.symbol for r in responses}
    assert symbols == {"BTC", "ETH", "SOL"}
    assert all(r.source == "fallback" for r in responses)
