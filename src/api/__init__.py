from src.api.auth import router as auth_router
from src.api.execution import router as execution_router
from src.api.portfolio import router as portfolio_router
from src.api.proof import router as proof_router
from src.api.trading import router as trading_router
from src.api.wallet import router as wallet_router

__all__ = [
    "auth_router",
    "execution_router",
    "portfolio_router",
    "proof_router",
    "trading_router",
    "wallet_router",
]
