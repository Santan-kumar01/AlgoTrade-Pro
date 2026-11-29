from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.schemas.portfolio_risk_alert import (
    PortfolioRiskAlertResponse,
    PortfolioRiskAlertsResponse,
)
from src.services.portfolio_risk_alert_service import RiskAlertSeverity


def valid_alert_data():
    return {
        "alert_id": "a" * 64,
        "severity": RiskAlertSeverity.WARNING,
        "risk_score": Decimal("35.50"),
        "risk_level": "MEDIUM",
        "message": "Portfolio concentration risk requires attention.",
        "risk_factors": ("asset_concentration",),
    }


def test_valid_risk_alert_response():
    response = PortfolioRiskAlertResponse(**valid_alert_data())

    assert response.severity == RiskAlertSeverity.WARNING
    assert response.risk_score == Decimal("35.50")
    assert response.risk_factors == ("asset_concentration",)


def test_valid_portfolio_risk_alerts_response():
    wallet_id = uuid4()

    response = PortfolioRiskAlertsResponse(
        wallet_id=wallet_id,
        alerts=[valid_alert_data()],
    )

    assert response.wallet_id == wallet_id
    assert len(response.alerts) == 1
    assert response.alerts[0].severity == RiskAlertSeverity.WARNING


def test_empty_alert_collection_is_valid():
    response = PortfolioRiskAlertsResponse(
        wallet_id=uuid4(),
        alerts=[],
    )

    assert response.alerts == ()


@pytest.mark.parametrize(
    "score",
    [
        Decimal("-0.01"),
        Decimal("100.01"),
    ],
)
def test_risk_score_outside_range_is_rejected(score):
    data = valid_alert_data()
    data["risk_score"] = score

    with pytest.raises(ValidationError):
        PortfolioRiskAlertResponse(**data)


@pytest.mark.parametrize(
    "score",
    [
        Decimal("0"),
        Decimal("100"),
    ],
)
def test_risk_score_boundaries_are_valid(score):
    data = valid_alert_data()
    data["risk_score"] = score

    response = PortfolioRiskAlertResponse(**data)

    assert response.risk_score == score


def test_invalid_severity_is_rejected():
    data = valid_alert_data()
    data["severity"] = "URGENT"

    with pytest.raises(ValidationError):
        PortfolioRiskAlertResponse(**data)


@pytest.mark.parametrize("alert_id", ["short", ""])
def test_invalid_alert_id_length_is_rejected(alert_id):
    data = valid_alert_data()
    data["alert_id"] = alert_id

    with pytest.raises(ValidationError):
        PortfolioRiskAlertResponse(**data)


def test_missing_required_field_is_rejected():
    data = valid_alert_data()
    del data["message"]

    with pytest.raises(ValidationError):
        PortfolioRiskAlertResponse(**data)
