from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.services.portfolio_risk_alert_service import RiskAlertSeverity


class PortfolioRiskAlertResponse(BaseModel):
    """A deterministic risk alert for a portfolio."""

    model_config = ConfigDict(from_attributes=True)

    alert_id: str = Field(min_length=64, max_length=64)
    severity: RiskAlertSeverity
    risk_score: Decimal = Field(ge=0, le=100)
    risk_level: str
    message: str
    risk_factors: tuple[str, ...]


class PortfolioRiskAlertsResponse(BaseModel):
    """Risk alerts returned for the authenticated wallet owner."""

    model_config = ConfigDict(from_attributes=True)

    wallet_id: UUID
    alerts: tuple[PortfolioRiskAlertResponse, ...]


class PortfolioRiskAlertHistoryItemResponse(BaseModel):
    """A persisted portfolio risk alert."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    alert_id: str = Field(min_length=64, max_length=64)
    severity: RiskAlertSeverity
    risk_score: Decimal = Field(ge=0, le=100)
    risk_level: str
    message: str
    risk_factors: tuple[str, ...]
    created_at: datetime
