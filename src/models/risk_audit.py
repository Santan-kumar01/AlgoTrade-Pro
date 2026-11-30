import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    JSON,
    Numeric,
    String,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base


class RiskAuditLog(Base):
    """Immutable audit log capturing pre-trade risk evaluation decisions."""

    __tablename__ = "risk_audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("wallets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    order_type: Mapped[str] = mapped_column(
        String(4),
        nullable=False,
    )

    requested_quantity: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    requested_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    execution_price: Mapped[Decimal] = mapped_column(
        Numeric(24, 8),
        nullable=False,
    )

    total_notional: Mapped[Decimal] = mapped_column(
        Numeric(28, 8),
        nullable=False,
    )

    decision: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        index=True,
    )

    violated_rules: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    risk_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
