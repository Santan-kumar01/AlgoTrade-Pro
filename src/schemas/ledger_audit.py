from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


LedgerAuditStatus = Literal["pending", "passed", "failed"]


class LedgerAuditResponse(BaseModel):
    """Public response for a wallet ledger integrity audit."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    wallet_id: UUID
    status: LedgerAuditStatus
    transactions_checked: int = Field(ge=0)
    failure_details: dict[str, Any] | None = None
    started_at: datetime
    completed_at: datetime | None = None


class LedgerAuditListResponse(BaseModel):
    """Paginated response containing wallet ledger audit history."""

    items: list[LedgerAuditResponse]
    limit: int = Field(ge=1, le=500)
    offset: int = Field(ge=0)
