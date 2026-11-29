from datetime import datetime, timezone
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field


class PriceResponse(BaseModel):
    """Schema representing asset market price response."""

    model_config = ConfigDict(from_attributes=True)

    symbol: str
    price: Decimal = Field(gt=0, description="Asset unit price in specified currency")
    currency: str = Field(default="USD", description="Quoted currency")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="Price timestamp (UTC)",
    )
    source: str = Field(
        default="alpha_vantage",
        description="Source of price data ('alpha_vantage', 'cache', or 'fallback')",
    )
