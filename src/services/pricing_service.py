import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any

import httpx

from src.core.config import settings
from src.schemas.pricing import PriceResponse

logger = logging.getLogger(__name__)


# Default reference prices for simulated fallback when external APIs are unconfigured or rate-limited
DEFAULT_REFERENCE_PRICES: dict[str, Decimal] = {
    "BTC": Decimal("65000.00000000"),
    "ETH": Decimal("3500.00000000"),
    "SOL": Decimal("150.00000000"),
    "AAPL": Decimal("180.00000000"),
    "MSFT": Decimal("420.00000000"),
    "GOOGL": Decimal("175.00000000"),
    "AMZN": Decimal("185.00000000"),
    "TSLA": Decimal("240.00000000"),
    "NVDA": Decimal("120.00000000"),
}


_UNSET = object()


class PricingService:
    """Async external asset pricing service with caching, rate-limit resilience and fallback."""

    ALPHA_VANTAGE_URL = "https://www.alphavantage.co/query"
    DEFAULT_CACHE_TTL_SECONDS = 60
    DEFAULT_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        cache_ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
        api_key: str | None | object = _UNSET,
    ) -> None:
        self._client = client
        self.cache_ttl = timedelta(seconds=cache_ttl_seconds)
        self._cache: dict[str, tuple[PriceResponse, datetime]] = {}

        if api_key is not _UNSET:
            if isinstance(api_key, str) and api_key.strip() and api_key != "your_api_key_here":
                self.api_key = api_key.strip()
            else:
                self.api_key = None
        elif settings.alpha_vantage_api_key is not None:
            raw_key = settings.alpha_vantage_api_key.get_secret_value().strip()
            self.api_key = raw_key if raw_key and raw_key != "your_api_key_here" else None
        else:
            self.api_key = None

    def _get_cached_price(
        self,
        symbol: str,
        allow_stale: bool = False,
    ) -> PriceResponse | None:
        """Retrieve price from in-memory cache if unexpired or if stale is allowed."""
        if symbol not in self._cache:
            return None

        cached_response, expires_at = self._cache[symbol]
        now = datetime.now(timezone.utc)

        if now <= expires_at:
            return PriceResponse(
                symbol=cached_response.symbol,
                price=cached_response.price,
                currency=cached_response.currency,
                timestamp=cached_response.timestamp,
                source="cache",
            )

        if allow_stale:
            return PriceResponse(
                symbol=cached_response.symbol,
                price=cached_response.price,
                currency=cached_response.currency,
                timestamp=cached_response.timestamp,
                source="cache",
            )

        return None

    def _cache_price(self, response: PriceResponse) -> None:
        """Store response in cache with configured TTL."""
        now = datetime.now(timezone.utc)
        expires_at = now + self.cache_ttl
        self._cache[response.symbol.upper()] = (response, expires_at)

    def _get_fallback_price(self, symbol: str) -> PriceResponse:
        """Generate deterministic fallback price for asset symbol."""
        sym = symbol.upper()
        price = DEFAULT_REFERENCE_PRICES.get(sym, Decimal("100.00000000"))
        now = datetime.now(timezone.utc)

        return PriceResponse(
            symbol=sym,
            price=price,
            currency="USD",
            timestamp=now,
            source="fallback",
        )

    async def get_price(self, symbol: str) -> PriceResponse:
        """Fetch current asset quote with caching, rate-limit handling, and fallback."""
        sym = symbol.upper()

        # 1. Check valid cache
        cached = self._get_cached_price(sym, allow_stale=False)
        if cached is not None:
            return cached

        # 2. Attempt external Alpha Vantage query if API key is configured
        if self.api_key:
            try:
                response = await self._fetch_from_alpha_vantage(sym)
                if response is not None:
                    self._cache_price(response)
                    return response
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                logger.warning(
                    "Network error fetching price for %s from external API: %s",
                    sym,
                    exc,
                )

        # 3. Fall back to stale cache if available
        stale = self._get_cached_price(sym, allow_stale=True)
        if stale is not None:
            return stale

        # 4. Fall back to reference pricing
        fallback = self._get_fallback_price(sym)
        self._cache_price(fallback)
        return fallback

    async def _fetch_from_alpha_vantage(self, symbol: str) -> PriceResponse | None:
        """Call Alpha Vantage GLOBAL_QUOTE API and parse response."""
        params = {
            "function": "GLOBAL_QUOTE",
            "symbol": symbol,
            "apikey": self.api_key,
        }

        if self._client is not None:
            resp = await self._client.get(
                self.ALPHA_VANTAGE_URL,
                params=params,
                timeout=self.DEFAULT_TIMEOUT_SECONDS,
            )
        else:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    self.ALPHA_VANTAGE_URL,
                    params=params,
                    timeout=self.DEFAULT_TIMEOUT_SECONDS,
                )

        if resp.status_code != 200:
            logger.warning(
                "Alpha Vantage returned HTTP status %s for symbol %s",
                resp.status_code,
                symbol,
            )
            return None

        data: dict[str, Any] = resp.json()

        # Handle rate-limit warnings from Alpha Vantage
        if "Note" in data or "Information" in data:
            logger.info("Alpha Vantage rate limit reached for symbol %s", symbol)
            return None

        quote = data.get("Global Quote")
        if not quote or "05. price" not in quote:
            logger.warning("Alpha Vantage returned empty quote for symbol %s", symbol)
            return None

        price_str = quote["05. price"]
        now = datetime.now(timezone.utc)

        return PriceResponse(
            symbol=symbol,
            price=Decimal(price_str),
            currency="USD",
            timestamp=now,
            source="alpha_vantage",
        )

    async def get_prices(self, symbols: list[str]) -> list[PriceResponse]:
        """Fetch quotes concurrently for multiple asset symbols."""
        if not symbols:
            return []

        tasks = [self.get_price(symbol) for symbol in symbols]
        results = await asyncio.gather(*tasks)
        return list(results)
