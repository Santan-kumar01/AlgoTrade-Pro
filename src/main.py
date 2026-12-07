from fastapi import FastAPI

from src.api.audit import router as audit_router
from src.api.auth import router as auth_router
from src.api.execution import router as execution_router
from src.api.portfolio import router as portfolio_router
from src.api.pricing import router as pricing_router
from src.api.proof import router as proof_router
from src.api.trading import router as trading_router
from src.api.wallet import router as wallet_router
from src.core.config import settings
from src.websocket.price_stream import router as websocket_router

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Educational algorithmic trading simulator API.",
)

app.include_router(auth_router, prefix="/api/v1")
app.include_router(wallet_router, prefix="/api/v1")
app.include_router(portfolio_router, prefix="/api/v1")
app.include_router(trading_router, prefix="/api/v1")
app.include_router(pricing_router, prefix="/api/v1")
app.include_router(proof_router, prefix="/api/v1")
app.include_router(audit_router, prefix="/api/v1")
app.include_router(execution_router, prefix="/api/v1")
app.include_router(websocket_router)


@app.get("/health", tags=["Health"])
async def health_check():
    """Check API availability."""

    return {"status": "healthy"}
