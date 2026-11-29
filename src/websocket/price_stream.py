import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
import random
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

router = APIRouter(tags=["WebSockets"])

DEFAULT_TRACKED_PRICES: dict[str, Decimal] = {
    "BTC": Decimal("65000.00"),
    "ETH": Decimal("3500.00"),
    "SOL": Decimal("150.00"),
    "AAPL": Decimal("180.00"),
    "MSFT": Decimal("420.00"),
    "GOOGL": Decimal("175.00"),
    "AMZN": Decimal("185.00"),
    "TSLA": Decimal("240.00"),
    "NVDA": Decimal("120.00"),
}


class MarketPriceSimulator:
    """Simulates realistic micro-market price fluctuations for financial assets."""

    def __init__(self, base_prices: dict[str, Decimal] | None = None) -> None:
        self._prices: dict[str, Decimal] = (
            base_prices.copy() if base_prices else DEFAULT_TRACKED_PRICES.copy()
        )

    def get_current_prices(self) -> dict[str, str]:
        """Return dict of symbol -> price string."""
        return {sym: str(price) for sym, price in self._prices.items()}

    def get_price(self, symbol: str) -> Decimal | None:
        """Get current stored price for a symbol."""
        return self._prices.get(symbol.upper())

    def generate_tick(self, symbol: str | None = None) -> dict[str, Any]:
        """Generate a small realistic percentage fluctuation for an asset (±0.05% to ±0.35%)."""
        if symbol is None:
            symbol = random.choice(list(self._prices.keys()))
        else:
            symbol = symbol.upper()
            if symbol not in self._prices:
                self._prices[symbol] = Decimal("100.00")

        current_price = self._prices[symbol]
        delta_pct = Decimal(str(round(random.uniform(-0.0035, 0.0035), 6)))
        new_price = max(
            Decimal("0.01"),
            (current_price * (Decimal("1") + delta_pct)).quantize(Decimal("0.00000001")),
        )
        self._prices[symbol] = new_price

        now = datetime.now(timezone.utc)
        return {
            "type": "price_update",
            "symbol": symbol,
            "price": str(new_price),
            "currency": "USD",
            "change_pct": float(round(delta_pct * Decimal("100"), 4)),
            "timestamp": now.isoformat(),
        }

    def generate_all_ticks(self) -> list[dict[str, Any]]:
        """Generate ticks for all tracked assets."""
        return [self.generate_tick(sym) for sym in list(self._prices.keys())]


class ConnectionManager:
    """Manages active WebSocket connections and topic subscriptions."""

    def __init__(self, simulator: MarketPriceSimulator | None = None) -> None:
        self.active_connections: dict[WebSocket, set[str] | None] = {}
        self.simulator = simulator or MarketPriceSimulator()
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket, symbols: list[str] | None = None) -> None:
        """Accept WebSocket connection and store initial symbol filter."""
        await websocket.accept()
        async with self._lock:
            sub_set = {s.upper() for s in symbols} if symbols else None
            self.active_connections[websocket] = sub_set
        logger.info("WebSocket client connected. Total active: %d", len(self.active_connections))

    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove WebSocket connection safely."""
        async with self._lock:
            self.active_connections.pop(websocket, None)
        logger.info("WebSocket client disconnected. Total active: %d", len(self.active_connections))

    def set_subscriptions(self, websocket: WebSocket, symbols: list[str] | None) -> None:
        """Update subscription filter for a connected client."""
        if websocket in self.active_connections:
            self.active_connections[websocket] = (
                {s.upper() for s in symbols} if symbols else None
            )

    async def broadcast_tick(self, tick_data: dict[str, Any]) -> None:
        """Broadcast tick update to all clients subscribed to this asset symbol."""
        symbol = tick_data.get("symbol")
        dead_sockets: list[WebSocket] = []

        connections = list(self.active_connections.items())
        for ws, sub_set in connections:
            if sub_set is None or (symbol and symbol in sub_set):
                try:
                    await ws.send_json(tick_data)
                except Exception:
                    dead_sockets.append(ws)

        if dead_sockets:
            async with self._lock:
                for ws in dead_sockets:
                    self.active_connections.pop(ws, None)

    async def broadcast_json(self, message: dict[str, Any]) -> None:
        """Broadcast arbitrary JSON message to all active clients."""
        dead_sockets: list[WebSocket] = []
        connections = list(self.active_connections.keys())
        for ws in connections:
            try:
                await ws.send_json(message)
            except Exception:
                dead_sockets.append(ws)

        if dead_sockets:
            async with self._lock:
                for ws in dead_sockets:
                    self.active_connections.pop(ws, None)

    async def broadcast_simulated_price_ticks(self, interval_seconds: float = 2.0) -> None:
        """Periodic background task that generates and broadcasts simulated ticks."""
        while True:
            try:
                await asyncio.sleep(interval_seconds)
                if self.active_connections:
                    tick = self.simulator.generate_tick()
                    await self.broadcast_tick(tick)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Error in price stream broadcast loop: %s", exc)


price_manager = ConnectionManager()


@router.websocket("/ws/prices")
async def websocket_price_endpoint(websocket: WebSocket) -> None:
    """
    WebSocket endpoint for simulated live asset price streaming.

    Supported client messages (JSON format):
    - {"type": "ping"} -> replies {"type": "pong"}
    - {"type": "subscribe", "symbols": ["BTC", "AAPL"]} -> filters stream
    - {"type": "unsubscribe"} -> clears filter, streams all symbols
    - {"type": "get_prices"} -> returns current market price snapshot
    """
    await price_manager.connect(websocket)

    try:
        await websocket.send_json({
            "type": "connected",
            "message": "Connected to AlgoTrade Pro simulated live price stream.",
            "available_symbols": list(DEFAULT_TRACKED_PRICES.keys()),
            "snapshot": price_manager.simulator.get_current_prices(),
        })

        while True:
            data = await websocket.receive_text()
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_json({
                    "type": "error",
                    "message": "Invalid JSON format. Expected JSON object.",
                })
                continue

            msg_type = message.get("type")

            if msg_type == "ping":
                await websocket.send_json({
                    "type": "pong",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })

            elif msg_type == "subscribe":
                symbols = message.get("symbols", [])
                if isinstance(symbols, list):
                    price_manager.set_subscriptions(websocket, symbols)
                    await websocket.send_json({
                        "type": "subscribed",
                        "symbols": [s.upper() for s in symbols],
                    })
                else:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Field 'symbols' must be a list of string symbols.",
                    })

            elif msg_type == "unsubscribe":
                price_manager.set_subscriptions(websocket, None)
                await websocket.send_json({
                    "type": "unsubscribed",
                    "message": "Subscribed to all symbols.",
                })

            elif msg_type == "get_prices":
                await websocket.send_json({
                    "type": "snapshot",
                    "data": price_manager.simulator.get_current_prices(),
                })

            else:
                await websocket.send_json({
                    "type": "error",
                    "message": f"Unknown message type '{msg_type}'. Supported types: ping, subscribe, unsubscribe, get_prices.",
                })

    except WebSocketDisconnect:
        await price_manager.disconnect(websocket)
    except Exception as exc:
        logger.warning("WebSocket error for client: %s", exc)
        await price_manager.disconnect(websocket)
