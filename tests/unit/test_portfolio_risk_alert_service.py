from decimal import Decimal
from uuid import uuid4

import pytest

from src.services.portfolio_analytics_service import PortfolioAnalytics
from src.services.portfolio_risk_alert_service import (
    PortfolioRiskAlertService,
    RiskAlertSeverity,
)


def build_analytics(
    risk_score,
    wallet_id=None,
    risk_level="LOW",
    risk_factors=(),
):
    return PortfolioAnalytics(
        wallet_id=wallet_id or uuid4(),
        positions=(),
        currencies=(),
        risk_score=risk_score,
        risk_level=risk_level,
        risk_factors=risk_factors,
    )


@pytest.fixture
def service():
    return PortfolioRiskAlertService()


@pytest.mark.parametrize(
    ("score", "expected_severity"),
    [
        (Decimal("0"), RiskAlertSeverity.INFO),
        (Decimal("24.99"), RiskAlertSeverity.INFO),
        (Decimal("25"), RiskAlertSeverity.WARNING),
        (Decimal("49.99"), RiskAlertSeverity.WARNING),
        (Decimal("50"), RiskAlertSeverity.CRITICAL),
        (Decimal("100"), RiskAlertSeverity.CRITICAL),
    ],
)
def test_generates_expected_severity(service, score, expected_severity):
    analytics = build_analytics(score)

    alerts = service.generate_alerts(analytics)

    assert len(alerts) == 1
    assert alerts[0].severity == expected_severity
    assert alerts[0].risk_score == score


def test_alert_preserves_analytics_details(service):
    factors = ("asset_concentration", "single_asset_exposure")
    analytics = build_analytics(
        Decimal("55"),
        risk_level="HIGH",
        risk_factors=factors,
    )

    alert = service.generate_alerts(analytics)[0]

    assert alert.risk_level == "HIGH"
    assert alert.risk_factors == factors
    assert "critical" in alert.message.lower()


def test_alert_id_is_deterministic(service):
    wallet_id = uuid4()
    first = build_analytics(Decimal("60"), wallet_id=wallet_id)
    second = build_analytics(Decimal("60"), wallet_id=wallet_id)

    first_alert = service.generate_alerts(first)[0]
    second_alert = service.generate_alerts(second)[0]

    assert first_alert.alert_id == second_alert.alert_id


def test_alert_id_changes_when_wallet_changes(service):
    first = build_analytics(Decimal("60"))
    second = build_analytics(Decimal("60"))

    first_alert = service.generate_alerts(first)[0]
    second_alert = service.generate_alerts(second)[0]

    assert first_alert.alert_id != second_alert.alert_id


def test_alert_id_changes_when_score_changes(service):
    wallet_id = uuid4()
    first = build_analytics(Decimal("60"), wallet_id=wallet_id)
    second = build_analytics(Decimal("70"), wallet_id=wallet_id)

    first_alert = service.generate_alerts(first)[0]
    second_alert = service.generate_alerts(second)[0]

    assert first_alert.alert_id != second_alert.alert_id


def test_missing_risk_score_returns_empty_alerts(service):
    analytics = build_analytics(None)

    assert service.generate_alerts(analytics) == ()


def test_custom_thresholds_are_respected():
    service = PortfolioRiskAlertService(
        warning_threshold=Decimal("30"),
        critical_threshold=Decimal("70"),
    )

    warning_alert = service.generate_alerts(
        build_analytics(Decimal("30"))
    )[0]
    critical_alert = service.generate_alerts(
        build_analytics(Decimal("70"))
    )[0]

    assert warning_alert.severity == RiskAlertSeverity.WARNING
    assert critical_alert.severity == RiskAlertSeverity.CRITICAL


@pytest.mark.parametrize(
    "score",
    [
        Decimal("-0.01"),
        Decimal("100.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        25,
        25.0,
    ],
)
def test_invalid_risk_score_raises_value_error(service, score):
    analytics = build_analytics(score)

    with pytest.raises(ValueError, match="risk score"):
        service.generate_alerts(analytics)


def test_invalid_analytics_type_raises_type_error(service):
    with pytest.raises(TypeError, match="PortfolioAnalytics"):
        service.generate_alerts(None)


@pytest.mark.parametrize(
    ("warning", "critical"),
    [
        (Decimal("0"), Decimal("50")),
        (Decimal("-1"), Decimal("50")),
        (Decimal("25"), Decimal("0")),
        (Decimal("25"), Decimal("101")),
        (Decimal("50"), Decimal("50")),
        (Decimal("60"), Decimal("50")),
        (Decimal("NaN"), Decimal("80")),
        (Decimal("25"), Decimal("Infinity")),
        (25, Decimal("50")),
        (Decimal("25"), 50),
    ],
)
def test_invalid_thresholds_raise_value_error(warning, critical):
    with pytest.raises(ValueError):
        PortfolioRiskAlertService(
            warning_threshold=warning,
            critical_threshold=critical,
        )
