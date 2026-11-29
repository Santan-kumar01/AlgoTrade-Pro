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
            "source": "simulated",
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
            if symbols is None or "*" in symbols:
                self.active_connections[websocket] = None
            else:
                self.active_connections[websocket] = {
                    s.upper() for s in symbols if isinstance(s, str) and s.strip()
                }

    def subscribe(self, websocket: WebSocket, symbols: list[str]) -> set[str] | None:
        """
        Add symbols to client's subscription set, or set to None (all) if '*' is included.
        Returns the updated subscription state (None for all, or set of symbols).
        """
        if websocket not in self.active_connections:
            return None

        clean_symbols = [s.strip().upper() for s in symbols if isinstance(s, str) and s.strip()]
        if "*" in clean_symbols:
            self.active_connections[websocket] = None
            return None

        current = self.active_connections[websocket]
        if current is None:
            # If client was previously subscribed to all, subscribing to specific symbols restricts to those symbols
            new_sub = set(clean_symbols)
        else:
            new_sub = current.union(clean_symbols)

        self.active_connections[websocket] = new_sub
        return new_sub

    def unsubscribe(self, websocket: WebSocket, symbols: list[str] | None = None) -> set[str]:
        """
        Remove symbols from client's subscription set.
        If symbols is None or empty, completely stop all price tick delivery (set()).
        """
        if websocket not in self.active_connections:
            return set()

        if symbols is None or len(symbols) == 0:
            self.active_connections[websocket] = set()
            return set()

        clean_symbols = [s.strip().upper() for s in symbols if isinstance(s, str) and s.strip()]
        if "*" in clean_symbols:
            self.active_connections[websocket] = set()
            return set()

        current = self.active_connections[websocket]
        if current is None:
            all_symbols = set(self.simulator.get_current_prices().keys())
            new_sub = all_symbols - set(clean_symbols)
        else:
            new_sub = current - set(clean_symbols)

        self.active_connections[websocket] = new_sub
        return new_sub

    async def broadcast_tick(self, tick_data: dict[str, Any]) -> None:
        """Broadcast tick update to all clients subscribed to this asset symbol."""
        symbol = tick_data.get("symbol")
        dead_sockets: list[WebSocket] = []

        connections = list(self.active_connections.items())
        for ws, sub_set in connections:
            if sub_set is None:
                deliver = True
            elif len(sub_set) == 0:
                deliver = False
            else:
                deliver = bool(symbol and symbol.upper() in sub_set)

            if deliver:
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
    - {"type": "subscribe", "symbols": ["BTC", "AAPL"]} -> filters stream to specified symbols
    - {"type": "subscribe", "symbols": ["*"]} -> streams updates for all supported symbols
    - {"type": "unsubscribe"} -> stops all price updates while keeping connection open
    - {"type": "unsubscribe", "symbols": ["BTC"]} -> removes specific symbols from active stream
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
                raw_symbols = message.get("symbols")
                if raw_symbols is None:
                    price_manager.set_subscriptions(websocket, None)
                    await websocket.send_json({
                        "type": "subscribed",
                        "symbols": ["*"],
                        "message": "Subscribed to all symbols.",
                    })
                elif isinstance(raw_symbols, list):
                    if any(not isinstance(s, str) for s in raw_symbols):
                        await websocket.send_json({
                            "type": "error",
                            "message": "All elements in 'symbols' must be string symbols.",
                        })
                        continue

                    clean_symbols = [s.strip().upper() for s in raw_symbols if s.strip()]
                    if not clean_symbols:
                        await websocket.send_json({
                            "type": "error",
                            "message": "Field 'symbols' cannot be empty when provided.",
                        })
                        continue

                    if "*" in clean_symbols:
                        price_manager.set_subscriptions(websocket, None)
                        await websocket.send_json({
                            "type": "subscribed",
                            "symbols": ["*"],
                            "message": "Subscribed to all symbols.",
                        })
                    else:
                        active = price_manager.subscribe(websocket, clean_symbols)
                        active_list = sorted(list(active)) if active is not None else ["*"]
                        await websocket.send_json({
                            "type": "subscribed",
                            "symbols": active_list,
                            "message": f"Subscribed to {', '.join(active_list)}.",
                        })
                else:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Field 'symbols' must be a list of string symbols.",
                    })

            elif msg_type == "unsubscribe":
                raw_symbols = message.get("symbols")
                if raw_symbols is None:
                    price_manager.unsubscribe(websocket, None)
                    await websocket.send_json({
                        "type": "unsubscribed",
                        "symbols": [],
                        "message": "Unsubscribed from all price updates.",
                    })
                elif isinstance(raw_symbols, list):
                    if any(not isinstance(s, str) for s in raw_symbols):
                        await websocket.send_json({
                            "type": "error",
                            "message": "All elements in 'symbols' must be string symbols.",
                        })
                        continue

                    clean_symbols = [s.strip().upper() for s in raw_symbols if s.strip()]
                    if not clean_symbols or "*" in clean_symbols:
                        price_manager.unsubscribe(websocket, None)
                        await websocket.send_json({
                            "type": "unsubscribed",
                            "symbols": [],
                            "message": "Unsubscribed from all price updates.",
                        })
                    else:
                        remaining = price_manager.unsubscribe(websocket, clean_symbols)
                        await websocket.send_json({
                            "type": "unsubscribed",
                            "unsubscribed_symbols": clean_symbols,
                            "active_subscriptions": sorted(list(remaining)),
                            "message": f"Unsubscribed from {', '.join(clean_symbols)}.",
                        })
                else:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Field 'symbols' must be a list of string symbols.",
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
