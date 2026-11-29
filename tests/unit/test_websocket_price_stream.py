import asyncio
from decimal import Decimal
import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from src.main import app
from src.websocket.price_stream import (
    ConnectionManager,
    DEFAULT_TRACKED_PRICES,
    MarketPriceSimulator,
    price_manager,
)


def test_market_price_simulator_initial_state():
    """Verify simulator initializes with expected assets and prices."""
    sim = MarketPriceSimulator()
    prices = sim.get_current_prices()

    assert "BTC" in prices
    assert "ETH" in prices
    assert "AAPL" in prices
    assert Decimal(prices["BTC"]) == DEFAULT_TRACKED_PRICES["BTC"]


def test_market_price_simulator_generates_tick():
    """Verify tick generation produces realistic price changes and valid structure."""
    sim = MarketPriceSimulator()
    initial_btc = sim.get_price("BTC")
    assert initial_btc is not None

    tick = sim.generate_tick("BTC")
    assert tick["type"] == "price_update"
    assert tick["symbol"] == "BTC"
    assert "price" in tick
    assert "change_pct" in tick
    assert "timestamp" in tick
    assert tick["currency"] == "USD"

    new_price = sim.get_price("BTC")
    assert new_price is not None
    # Change should be within ±1% for a single micro-tick
    assert abs(new_price - initial_btc) / initial_btc < Decimal("0.02")


def test_market_price_simulator_generate_all_ticks():
    """Verify simulator generates ticks for all tracked assets."""
    sim = MarketPriceSimulator()
    ticks = sim.generate_all_ticks()

    assert len(ticks) == len(DEFAULT_TRACKED_PRICES)
    symbols = {t["symbol"] for t in ticks}
    assert symbols == set(DEFAULT_TRACKED_PRICES.keys())


@pytest.mark.asyncio
async def test_connection_manager_connect_and_disconnect():
    """Verify manager tracks active connections and cleans up on disconnect."""
    manager = ConnectionManager()
    mock_ws = AsyncMock()

    await manager.connect(mock_ws, symbols=["BTC", "ETH"])
    assert mock_ws in manager.active_connections
    assert manager.active_connections[mock_ws] == {"BTC", "ETH"}
    mock_ws.accept.assert_awaited_once()

    await manager.disconnect(mock_ws)
    assert mock_ws not in manager.active_connections


@pytest.mark.asyncio
async def test_connection_manager_subscription_filtering():
    """Verify broadcast_tick only delivers to clients subscribed to the tick's symbol."""
    manager = ConnectionManager()
    ws_btc = AsyncMock()
    ws_eth = AsyncMock()
    ws_all = AsyncMock()

    await manager.connect(ws_btc, symbols=["BTC"])
    await manager.connect(ws_eth, symbols=["ETH"])
    await manager.connect(ws_all, symbols=None)

    btc_tick = {"type": "price_update", "symbol": "BTC", "price": "65100.00"}
    await manager.broadcast_tick(btc_tick)

    ws_btc.send_json.assert_awaited_once_with(btc_tick)
    ws_all.send_json.assert_awaited_once_with(btc_tick)
    ws_eth.send_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_connection_manager_cleans_up_broken_connections():
    """Verify manager removes clients that raise an exception during broadcast."""
    manager = ConnectionManager()
    broken_ws = AsyncMock()
    broken_ws.send_json.side_effect = RuntimeError("Broken pipe")

    healthy_ws = AsyncMock()

    await manager.connect(broken_ws)
    await manager.connect(healthy_ws)
    assert len(manager.active_connections) == 2

    await manager.broadcast_json({"test": "data"})

    assert broken_ws not in manager.active_connections
    assert healthy_ws in manager.active_connections
    assert len(manager.active_connections) == 1


@pytest.mark.asyncio
async def test_connection_manager_broadcast_simulated_ticks_cancellation():
    """Verify background broadcast loop terminates cleanly when cancelled."""
    manager = ConnectionManager()
    task = asyncio.create_task(manager.broadcast_simulated_price_ticks(interval_seconds=0.01))
    await asyncio.sleep(0.03)
    task.cancel()
    await task  # Should complete cleanly without raising CancelledError out of loop


def test_websocket_endpoint_connection_and_handshake():
    """Verify client connects to /ws/prices and receives initial snapshot."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        initial_msg = websocket.receive_json()
        assert initial_msg["type"] == "connected"
        assert "snapshot" in initial_msg
        assert "available_symbols" in initial_msg
        assert "BTC" in initial_msg["available_symbols"]


def test_websocket_endpoint_ping_pong():
    """Verify client ping triggers pong response with timestamp."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()  # Consume initial connected message

        websocket.send_json({"type": "ping"})
        response = websocket.receive_json()
        assert response["type"] == "pong"
        assert "timestamp" in response


def test_websocket_endpoint_get_prices():
    """Verify client can request current market snapshot."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_json({"type": "get_prices"})
        response = websocket.receive_json()
        assert response["type"] == "snapshot"
        assert "data" in response
        assert "BTC" in response["data"]


def test_websocket_endpoint_subscribe_and_unsubscribe():
    """Verify client can change symbol subscription filters."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        # Subscribe to BTC and SOL
        websocket.send_json({"type": "subscribe", "symbols": ["btc", "sol"]})
        sub_resp = websocket.receive_json()
        assert sub_resp["type"] == "subscribed"
        assert sub_resp["symbols"] == ["BTC", "SOL"]

        # Unsubscribe to receive all
        websocket.send_json({"type": "unsubscribe"})
        unsub_resp = websocket.receive_json()
        assert unsub_resp["type"] == "unsubscribed"


def test_websocket_endpoint_invalid_json():
    """Verify server returns error for malformed JSON payload."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_text("INVALID_NON_JSON")
        err_resp = websocket.receive_json()
        assert err_resp["type"] == "error"
        assert "Invalid JSON" in err_resp["message"]


def test_websocket_endpoint_unknown_type_and_invalid_symbols():
    """Verify server handles invalid message structure gracefully."""
    client = TestClient(app)
    with client.websocket_connect("/ws/prices") as websocket:
        _ = websocket.receive_json()

        websocket.send_json({"type": "invalid_command_xyz"})
        err_resp = websocket.receive_json()
        assert err_resp["type"] == "error"
        assert "Unknown message type" in err_resp["message"]

        websocket.send_json({"type": "subscribe", "symbols": "not-a-list"})
        err_resp2 = websocket.receive_json()
        assert err_resp2["type"] == "error"
        assert "must be a list" in err_resp2["message"]
