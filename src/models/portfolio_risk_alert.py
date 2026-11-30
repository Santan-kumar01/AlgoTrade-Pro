import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    JSON,
    Numeric,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, TimestampMixin


class PortfolioRiskAlert(TimestampMixin, Base):
    """Persisted portfolio risk alert history."""

    __tablename__ = "portfolio_risk_alerts"

    __table_args__ = (
        CheckConstraint(
            "severity IN ('INFO', 'WARNING', 'CRITICAL')",
            name="severity_valid",
        ),
        CheckConstraint(
            "risk_score >= 0 AND risk_score <= 100",
            name="risk_score_valid",
        ),
        Index(
            "ix_portfolio_risk_alerts_wallet_created",
            "wallet_id",
            "created_at",
        ),
        Index(
            "ix_portfolio_risk_alerts_wallet_severity",
            "wallet_id",
            "severity",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    alert_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        index=True,
    )

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
    )

    severity: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    risk_score: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )

    risk_level: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    message: Mapped[str] = mapped_column(
        String(500),
        nullable=False,
    )

    risk_factors: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
