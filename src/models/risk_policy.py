import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, TimestampMixin


class RiskPolicy(TimestampMixin, Base):
    """Configurable risk management policies for users and global defaults."""

    __tablename__ = "risk_policies"

    __table_args__ = (
        CheckConstraint(
            "(is_global = TRUE AND user_id IS NULL) OR "
            "(is_global = FALSE AND user_id IS NOT NULL)",
            name="ck_risk_policies_global_or_user",
        ),
        CheckConstraint(
            "max_order_notional > 0",
            name="ck_max_order_notional_positive",
        ),
        CheckConstraint(
            "max_asset_exposure_pct > 0 AND max_asset_exposure_pct <= 100",
            name="ck_max_asset_exposure_pct_valid",
        ),
        CheckConstraint(
            "daily_loss_limit > 0",
            name="ck_daily_loss_limit_positive",
        ),
        CheckConstraint(
            "max_trades_per_minute > 0",
            name="ck_max_trades_per_minute_positive",
        ),
        CheckConstraint(
            "consecutive_loss_threshold > 0",
            name="ck_consecutive_loss_threshold_positive",
        ),
        CheckConstraint(
            "cooldown_period_seconds > 0",
            name="ck_cooldown_period_seconds_positive",
        ),
        CheckConstraint(
            "duplicate_order_window_seconds >= 0",
            name="ck_duplicate_order_window_seconds_non_negative",
        ),
        CheckConstraint(
            "max_price_deviation_pct > 0 AND max_price_deviation_pct <= 100",
            name="ck_max_price_deviation_pct_valid",
        ),
        CheckConstraint(
            "max_quote_age_seconds > 0",
            name="ck_max_quote_age_seconds_positive",
        ),
        Index(
            "uq_risk_policies_global",
            "is_global",
            unique=True,
            postgresql_where=text("is_global = true"),
        ),
        Index(
            "uq_risk_policies_user_id",
            "user_id",
            unique=True,
            postgresql_where=text("is_global = false"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )

    is_global: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    max_order_notional: Mapped[Decimal] = mapped_column(
        Numeric(20, 8),
        nullable=False,
        default=Decimal("50000.00000000"),
        server_default=text("50000.00000000"),
    )

    max_asset_exposure_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("30.00"),
        server_default=text("30.00"),
    )

    daily_loss_limit: Mapped[Decimal] = mapped_column(
        Numeric(20, 8),
        nullable=False,
        default=Decimal("10000.00000000"),
        server_default=text("10000.00000000"),
    )

    max_trades_per_minute: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=10,
        server_default=text("10"),
    )

    consecutive_loss_threshold: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
        server_default=text("3"),
    )

    cooldown_period_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=300,
        server_default=text("300"),
    )

    duplicate_order_window_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=5,
        server_default=text("5"),
    )

    max_price_deviation_pct: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("5.00"),
        server_default=text("5.00"),
    )

    max_quote_age_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=60,
        server_default=text("60"),
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )
