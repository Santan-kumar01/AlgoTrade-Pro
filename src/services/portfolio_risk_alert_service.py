from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from hashlib import sha256

from src.services.portfolio_analytics_service import PortfolioAnalytics


ZERO = Decimal("0")
HUNDRED = Decimal("100")


class RiskAlertSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class PortfolioRiskAlert:
    alert_id: str
    severity: RiskAlertSeverity
    risk_score: Decimal
    risk_level: str
    message: str
    risk_factors: tuple[str, ...]


class PortfolioRiskAlertService:
    """Generate deterministic alerts from portfolio risk analytics."""

    def __init__(
        self,
        warning_threshold: Decimal = Decimal("25"),
        critical_threshold: Decimal = Decimal("50"),
    ) -> None:
        self._validate_thresholds(
            warning_threshold,
            critical_threshold,
        )
        self.warning_threshold = warning_threshold
        self.critical_threshold = critical_threshold

    @staticmethod
    def _validate_thresholds(
        warning_threshold: Decimal,
        critical_threshold: Decimal,
    ) -> None:
        for name, threshold in (
            ("warning_threshold", warning_threshold),
            ("critical_threshold", critical_threshold),
        ):
            if (
                not isinstance(threshold, Decimal)
                or not threshold.is_finite()
                or threshold <= ZERO
                or threshold > HUNDRED
            ):
                raise ValueError(
                    f"{name} must be a finite Decimal "
                    "greater than 0 and at most 100."
                )

        if warning_threshold >= critical_threshold:
            raise ValueError(
                "warning_threshold must be lower than critical_threshold."
            )

    @staticmethod
    def _create_alert_id(
        wallet_id: str,
        risk_score: Decimal,
        severity: RiskAlertSeverity,
    ) -> str:
        identity = f"{wallet_id}:{risk_score}:{severity.value}"
        return sha256(identity.encode("utf-8")).hexdigest()

    def generate_alerts(
        self,
        analytics: PortfolioAnalytics,
    ) -> tuple[PortfolioRiskAlert, ...]:
        """Generate at most one alert for a valid portfolio risk score."""

        if not isinstance(analytics, PortfolioAnalytics):
            raise TypeError(
                "analytics must be a PortfolioAnalytics instance."
            )

        score = analytics.risk_score

        if score is None:
            return ()

        if (
            not isinstance(score, Decimal)
            or not score.is_finite()
            or score < ZERO
            or score > HUNDRED
        ):
            raise ValueError(
                "Portfolio risk score must be between 0 and 100."
            )

        if score >= self.critical_threshold:
            severity = RiskAlertSeverity.CRITICAL
            message = (
                f"Portfolio concentration risk is critical at {score}%."
            )
        elif score >= self.warning_threshold:
            severity = RiskAlertSeverity.WARNING
            message = (
                f"Portfolio concentration risk requires attention at {score}%."
            )
        else:
            severity = RiskAlertSeverity.INFO
            message = (
                f"Portfolio concentration risk is low at {score}%."
            )

        alert = PortfolioRiskAlert(
            alert_id=self._create_alert_id(
                str(analytics.wallet_id),
                score,
                severity,
            ),
            severity=severity,
            risk_score=score,
            risk_level=analytics.risk_level or "UNKNOWN",
            message=message,
            risk_factors=analytics.risk_factors,
        )

        return (alert,)
