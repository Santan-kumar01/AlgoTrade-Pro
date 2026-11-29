from fastapi import APIRouter, Depends, HTTPException, Query, status

from src.schemas.pricing import PriceResponse
from src.services.pricing_service import PricingService

router = APIRouter(prefix="/prices", tags=["Pricing"])


def get_pricing_service() -> PricingService:
    """Dependency provider for PricingService."""
    return PricingService()


@router.get(
    "/{symbol}",
    response_model=PriceResponse,
    summary="Get current market price for an asset symbol",
)
async def get_asset_price(
    symbol: str,
    pricing_service: PricingService = Depends(get_pricing_service),
) -> PriceResponse:
    """Retrieve current market price for a financial asset symbol with resilient fallback."""
    clean_symbol = symbol.strip().upper()
    if not clean_symbol or len(clean_symbol) > 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid asset symbol format.",
        )

    return await pricing_service.get_price(clean_symbol)


@router.get(
    "",
    response_model=list[PriceResponse],
    summary="Get current market prices for multiple symbols",
)
async def get_multiple_asset_prices(
    symbols: list[str] = Query(
        default=["BTC", "ETH", "AAPL", "MSFT", "GOOGL"],
        description="List of asset symbols to quote",
    ),
    pricing_service: PricingService = Depends(get_pricing_service),
) -> list[PriceResponse]:
    """Retrieve market prices for multiple asset symbols concurrently."""
    clean_symbols = [s.strip().upper() for s in symbols if s.strip()]
    if not clean_symbols:
        return []

    return await pricing_service.get_prices(clean_symbols)
